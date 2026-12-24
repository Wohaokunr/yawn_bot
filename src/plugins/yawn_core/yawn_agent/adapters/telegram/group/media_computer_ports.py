# ruff: noqa: TID252
"""Telegram room bindings for QQ stickers and scoped virtual computer file tools.

An operator-provisioned sticker index belongs to one bot/room. Computer outputs
belong to one bot, room *and* actor. Neither port consults QQ or private data.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.plugins.yawn_core.yawn_agent.sandbox import policy as sandbox_policy
from src.plugins.yawn_core.yawn_agent.sandbox.client import SandboxClient, SandboxError
from src.plugins.yawn_core.yawn_agent.sandbox.inbox import Attachment as InboxAttachment
from src.plugins.yawn_core.yawn_agent.sandbox.output import read_workspace_file
from src.plugins.yawn_core.yawn_agent.sandbox.refs import (
    SANDBOX_REF_PREFIX,
    parse_sandbox_ref,
)
from src.plugins.yawn_core.yawn_agent.schedule.wake import in_scheduled_wake
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_PERMISSION, ToolError
from src.plugins.yawn_core.yawn_agent.tools.execution import ToolHandlerResult
from src.plugins.yawn_core.yawn_agent.tools.handlers.sandbox import (
    ScopedGroupPython,
    delete_workspace_file,
    list_workspace_files,
    run_scoped_group_python,
)
from src.plugins.yawn_core.yawn_agent.tools.support import _tool_result_limit
from src.yawn_telegram_adapter import Adapter

from ..private.attachment_export import _original
from .file_catalog import (
    catalog_binding,
    file_query,
    group_document_name,
    is_catalog_request,
)
from .inbox import group_inbox_binding, quoted_group_document
from .member import current_group_member
from .sticker_intake import group_sticker_intake_binding
from .stickers import STICKERS, group_sticker_bindings

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolExecutionContext,
    )

SANDBOX = "TELEGRAM_GROUP_AGENT_SANDBOX"
SANDBOX_PYTHON = "TELEGRAM_GROUP_AGENT_SANDBOX_PYTHON"
SANDBOX_FILE_PROPOSALS = "TELEGRAM_GROUP_AGENT_SANDBOX_FILE_PROPOSALS"
GROUP_RETURNABLE_FILE = (
    r"out/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\.(?:png|jpg|jpeg|txt|csv|xlsx|pdf)"
)
_EXPLICIT_PYTHON = re.compile(
    rf"运行 Python(?: 并回传 (?P<output>{GROUP_RETURNABLE_FILE}))?"
    r"[ \t]*\n```python\n(?P<code>.+?)\n```",
    re.DOTALL,
)
_MAX_GROUP_ARTIFACT_BYTES = 10 * 1024 * 1024


def group_actor_workspace(  # noqa: PLR0913 - both native and canonical scope
    bot: int, room: int, actor: int, *, bot_key: int, room_key: int, actor_key: int
) -> str:
    """Stable runner-safe name, independent of QQ/group/private namespaces."""
    identity = (
        f"telegram/group/v1:{bot}:{room}:{actor}:{bot_key}:{room_key}:{actor_key}"
    )
    return "tggr" + hashlib.sha256(identity.encode("ascii")).hexdigest()[:40]


def _closed() -> ToolError:
    return ToolError("这个工具在当前 Telegram 群不可用", code=ERROR_PERMISSION)


def _deletion_path(
    incoming: IncomingMessage, event: GroupMessageEvent, request_text: str | None
) -> str | None:
    text = (request_text or incoming.text).strip()
    prefix = next(
        (p for p in ("删除沙箱文件 ", "删掉沙箱文件 ") if text.startswith(p)), None
    )
    if (
        prefix is None
        or incoming.forwarded
        or event.has_protected_content
        or incoming.message_id != str(event.message_id)
        or not incoming.text.rstrip().endswith(text)
    ):
        return None
    raw = text.removeprefix(prefix).strip()
    if not raw.isprintable():
        return None
    try:
        return parse_sandbox_ref(raw)
    except ValueError:
        return None


async def deliver_group_sandbox_output(  # noqa: PLR0913
    bot: Bot, *, room: int, client: SandboxClient, workspace: str,
    path: str, output: dict[str, Any], current: Callable[[], Awaitable[bool]],
    caption: str = "",
) -> dict[str, Any]:
    """Return only the named file newly created by this authorized run."""
    ref = SANDBOX_REF_PREFIX + path
    if (
        not re.fullmatch(GROUP_RETURNABLE_FILE, path)
        or output.get("ok") is not True
        or not any(
            row.get("ref") == ref and row.get("new") is True
            for row in output.get("files", [])
        )
        or not isinstance(bot.adapter, Adapter)
        or not await current()
    ):
        return {"ref": ref, "status": "not_sent"}
    try:
        data, _, _ = await client.read_file(
            workspace, path, max_bytes=_MAX_GROUP_ARTIFACT_BYTES,
        )
    except SandboxError:
        return {"ref": ref, "status": "not_sent"}
    return await send_group_sandbox_document(
        bot, room=room, path=path, data=data, current=current,
        **({"caption": caption} if caption else {}),
    )


async def read_group_sandbox_document(
    client: SandboxClient, workspace: str, path: str,
) -> bytes | None:
    if group_document_name(path) is None:
        return None
    try:
        await sandbox_policy.require_offline_private_runner(client)
        data, _, _ = await client.read_file(
            workspace, path, max_bytes=_MAX_GROUP_ARTIFACT_BYTES,
        )
    except (sandbox_policy.SandboxPolicyError, SandboxError):
        return None
    return data if 0 < len(data) <= _MAX_GROUP_ARTIFACT_BYTES else None


async def send_group_sandbox_document(  # noqa: PLR0913 - upload options
    bot: Bot, *, room: int, path: str, data: bytes,
    current: Callable[[], Awaitable[bool]], caption: str = "",
) -> dict[str, Any]:
    ref = SANDBOX_REF_PREFIX + path
    name = group_document_name(path)
    if (
        not isinstance(bot.adapter, Adapter)
        or name is None
        or not 0 < len(data) <= _MAX_GROUP_ARTIFACT_BYTES or not await current()
    ):
        return {"ref": ref, "status": "not_sent"}
    try:
        receipt = await bot.adapter.send_guarded_group_agent_artifact(
            bot, chat_id=room, name=name, data=data,
            before_attempt=current, **({"caption": caption} if caption else {}),
        )
    except (TelegramOutboundAuthorizationError, ValueError):
        return {"ref": ref, "status": "not_sent"}
    except (TelegramAdapterException, TelegramRateLimitError):
        receipt = None
    if receipt is None:
        return {"ref": ref, "status": "unconfirmed"}
    return {"ref": ref, "status": "sent", "message_id": receipt}


async def run_group_file_kit(  # noqa: C901, PLR0913 - exact room and actor
    bot: Bot, *, room: int, actor: int, bot_key: int, context: ToolExecutionContext,
    source: str, current: Callable[[], Awaitable[bool]],
    scheduled: bool = True, caption: str = "",
) -> str:
    """Reuse the QQ kit and group quota; never run scheduled caller-supplied code."""
    from secrets import token_hex

    from src.plugins.yawn_core.yawn_agent.sandbox.computer_kits import (
        capability_code,
        parse_output,
    )

    from ..file_grants import (
        approved_telegram_file_kit,
        telegram_file_kit_output_suffix,
    )
    from .schedule_wake import TELEGRAM_GROUP_SCHEDULE_FILES

    kit = approved_telegram_file_kit(source, allow_excel=True, allow_pdf=True)
    if kit is None or context.actor_user_id is None:
        return "not_sent"
    capability = kit["capability"]
    suffix = telegram_file_kit_output_suffix(capability)
    label = "scheduled" if scheduled else "confirmed"
    output = f"out/{label}-{token_hex(8)}.{suffix}"
    workspace = group_actor_workspace(
        int(bot.self_id), room, actor, bot_key=bot_key,
        room_key=context.group_id, actor_key=context.actor_user_id,
    )
    client = SandboxClient()

    switch = TELEGRAM_GROUP_SCHEDULE_FILES if scheduled else SANDBOX_FILE_PROPOSALS

    async def authorized() -> bool:
        if os.getenv(switch) != "1" or os.getenv(SANDBOX) != "1":
            return False
        settings = sandbox_policy.load_settings()
        return (
            settings.enabled and settings.group_open(context.group_id)
            and await current()
        )

    async def execution_current() -> bool:
        if not await authorized():
            return False
        try:
            await sandbox_policy.require_offline_private_runner(client)
        except (sandbox_policy.SandboxPolicyError, SandboxError):
            return False
        return await authorized()

    code = capability_code(capability, {**kit["args"], "output": output})
    try:
        result = await run_scoped_group_python(
            code, context, ScopedGroupPython(client, workspace, execution_current),
        )
    except ToolError as error:
        return "disabled" if error.code == ERROR_PERMISSION else "not_sent"
    if not result.result.get("ok"):
        return "not_sent"
    detail = parse_output(str(result.result.get("stdout") or ""))
    if not detail or detail.get("ok") is not True:
        return "not_sent"
    if not await execution_current():
        return "disabled"
    receipt = await deliver_group_sandbox_output(
        bot, room=room, client=client, workspace=workspace, path=output,
        output=result.result, current=execution_current,
        **({"caption": caption} if caption else {}),
    )
    return str(receipt["status"])


async def media_computer_bindings(  # noqa: C901, PLR0912, PLR0913, PLR0915 - bind scoped ports once per admitted turn
    *,
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    group_id: int,
    user_id: int,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    request_text: str | None = None,
) -> dict[str, NativeToolBinding]:
    if os.getenv(STICKERS) != "1" and os.getenv(SANDBOX) != "1":
        return {}
    native_bot = int(bot.self_id)
    room, actor = event.chat.id, event.from_.id
    if not (
        incoming.platform is Platform.TELEGRAM
        and incoming.scope == "group"
        and event.chat.type in {"group", "supergroup"}
        and native_bot > 0 > room
        and actor > 0
        and incoming.chat.platform_id == str(room)
        and incoming.sender.platform_id == str(actor)
        and all(key < 0 for key in (group_id, user_id, bot_id))
    ):
        return {}

    from src.plugins.yawn_core.yawn_agent.tools.execution import NativeToolBinding

    bindings: dict[str, NativeToolBinding] = {}

    def require_context(context: ToolExecutionContext) -> None:
        if (context.group_id, context.actor_user_id) != (group_id, user_id):
            raise _closed()

    native_text = (request_text or incoming.text).strip()
    catalog_turn = is_catalog_request(native_text)
    if os.getenv(STICKERS) == "1" and not catalog_turn:
        native_request = request_text if request_text is not None else incoming.text
        original = (
            not incoming.forwarded
            and incoming.text.rstrip().endswith(native_request.strip())
            and incoming.message_id == str(event.message_id)
            and not event.has_protected_content
        )
        bindings.update(
            await group_sticker_bindings(
                bot=bot,
                room=room,
                actor=actor,
                group=group_id,
                request=native_request if original else None,
                allowed=allowed,
                require_context=require_context,
            )
        )

        if original:
            from .sticker_owner import owner_bindings

            bindings.update(await owner_bindings(
                bot, event, group=group_id, owner=user_id, request=native_request,
                allowed=allowed, require_context=require_context,
            ))
        if original and (
            collect := await group_sticker_intake_binding(
                bot, event, incoming, group_id=group_id, owner_id=user_id,
                request=native_request,
                allowed=allowed, require_context=require_context,
            )
        ) is not None:
            name = (
                "steal_sticker" if native_request.startswith("同意收藏表情")
                else "save_sticker"
            )
            bindings[name] = collect

    if os.getenv(SANDBOX) != "1":
        return bindings

    workspace = group_actor_workspace(
        native_bot, room, actor, bot_key=bot_id, room_key=group_id, actor_key=user_id
    )

    def configured() -> sandbox_policy.SandboxSettings | None:
        if os.getenv(SANDBOX) != "1":
            return None
        settings = sandbox_policy.load_settings()
        return settings if settings.enabled and settings.group_open(group_id) else None

    async def current_admin() -> bool:
        if event.sender_chat is not None or event.from_.is_bot:
            return False
        try:
            member = await current_group_member(bot, room, actor)
        except (TelegramAdapterException, TimeoutError):
            return False
        return (
            member is not None
            and member.status in {"creator", "administrator"}
            and not member.user.is_bot
        )

    async def computer_grant() -> bool:
        if configured() is None or not await allowed():
            return False
        settings = configured()
        if settings is None:
            return False
        if not settings.admin_only:
            return True
        if incoming.forwarded or incoming.message_id != str(event.message_id):
            return False
        return await current_admin() and await allowed() and configured() is not None

    async def runner_offline(client: SandboxClient) -> bool:
        try:
            await sandbox_policy.require_offline_private_runner(client)
        except (sandbox_policy.SandboxPolicyError, SandboxError):
            return False
        return True

    async def ready_client() -> SandboxClient | None:
        if not await computer_grant():
            return None
        client = SandboxClient()
        if await runner_offline(client) and await computer_grant():
            return client
        return None

    async def populated(client: SandboxClient) -> bool:
        try:
            # Check only this member's workspace; never create one.
            contents = await client.list_files(workspace, limit=1)
        except SandboxError:
            return False
        return (
            isinstance(contents, dict)
            and bool(contents.get("items"))
            and await computer_grant()
        )

    async def scoped_client() -> SandboxClient | None:
        client = await ready_client()
        return client if client is not None and await populated(client) else None

    async def computer_open() -> bool:
        return await scoped_client() is not None

    if catalog_turn:
        # A narrow file query is never consent to wider workspace or attachment reads.
        query = file_query(native_text)
        if (
            query and _original(event) and not incoming.forwarded
            and not event.from_.is_bot
            and getattr(event, "edit_date", None) is None and not in_scheduled_wake()
            and incoming.message_id == str(event.message_id)
            and incoming.text.rstrip().endswith(native_text)
        ):
            bindings[query.tool] = catalog_binding(
                query, workspace=workspace, group=group_id, actor=user_id,
                ready=ready_client, allowed=computer_grant,
            )
        return bindings

    if (
        incoming.attachments
        and not incoming.forwarded
        and not event.has_protected_content
        and incoming.message_id == str(event.message_id)
        and incoming.text.rstrip().endswith(native_text)
        and await computer_grant()
    ):
        # Only the original speaker's current message: no reply, history, or file ID.
        rows = tuple(
            InboxAttachment(
                str(index),
                {"document": "file", "photo": "image"}.get(
                    item.kind.value, item.kind.value
                ),
                "current",
                {"name": item.file_name, "size": item.size_bytes},
                index,
            ).summary()
            for index, item in enumerate(incoming.attachments, 1)
        )

        async def current_attachments(
            args: dict[str, Any], context: ToolExecutionContext
        ) -> ToolHandlerResult:
            require_context(context)
            if not await computer_grant():
                raise _closed()
            limit = _tool_result_limit(args, default=15, maximum=30)
            return ToolHandlerResult(
                {
                    "current_turn": list(rows[:limit]),
                    "recent": [],
                    "note": "仅列本条原始消息的附件，不下载内容或读取群历史。",
                }
            )

        bindings["list_chat_attachments"] = NativeToolBinding(
            available=computer_grant,
            execute=current_attachments,
            fields=frozenset({"limit"}),
        )

        if (
            native_text == "文件入箱"
            and len(incoming.attachments) == 1
            and _original(event)
            and getattr(event, "edit_date", None) is None
            and getattr(event, "media_group_id", None) is None
        ):
            inbox = group_inbox_binding(
                bot=bot,
                document=incoming.attachments[0],
                group_id=group_id,
                workspace=workspace,
                allowed=computer_grant,
                require_context=require_context,
            )
            if inbox is not None and await inbox.available():
                bindings["import_attachments"] = inbox

    quoted = quoted_group_document(event, incoming, native_text)
    if quoted is not None:
        quote_inbox = group_inbox_binding(
            bot=bot, document=quoted, group_id=group_id, workspace=workspace,
            allowed=computer_grant, require_context=require_context, quoted=True,
        )
        if quote_inbox is not None and await quote_inbox.available():
            bindings["import_group_file"] = quote_inbox

    python_request = _EXPLICIT_PYTHON.fullmatch(native_text)
    code = ""
    return_path = None
    if (
        python_request is not None
        and not incoming.forwarded
        and not event.has_protected_content
        and incoming.message_id == str(event.message_id)
        and incoming.text.rstrip().endswith(native_text)
        and "```" not in python_request["code"]
        and 0 < len(python_request["code"]) <= 20000  # noqa: PLR2004 - original schema cap
        and python_request["code"].strip()
    ):
        code = python_request["code"]
        return_path = python_request["output"]

    used_python = False

    async def python_granted() -> bool:
        return bool(
            code and os.getenv(SANDBOX_PYTHON) == "1" and configured() is not None
            and await allowed() and await current_admin()
            and await allowed() and os.getenv(SANDBOX_PYTHON) == "1"
            and configured() is not None
        )

    async def python_client() -> SandboxClient | None:
        if not await python_granted():
            return None
        client = SandboxClient()
        if await runner_offline(client) and await python_granted():
            return client
        return None

    async def python_available() -> bool:
        return not used_python and await python_client() is not None

    async def execute_python(
        args: dict[str, Any], context: ToolExecutionContext,
    ) -> ToolHandlerResult:
        nonlocal used_python
        require_context(context)
        if used_python or args != {"code": code}:
            raise _closed()
        if (client := await python_client()) is None or used_python:
            raise _closed()
        used_python = True

        async def execution_current() -> bool:
            return await runner_offline(client) and await python_granted()

        result = await run_scoped_group_python(
            code, context, ScopedGroupPython(client, workspace, execution_current),
        )
        if return_path is not None:
            result.result["document"] = await deliver_group_sandbox_output(
                bot, room=room, client=client, workspace=workspace, path=return_path,
                output=result.result, current=execution_current,
            )
        return result

    path = _deletion_path(incoming, event, request_text)

    def computer(name: str) -> NativeToolBinding:
        async def execute(
            args: dict[str, Any], context: ToolExecutionContext
        ) -> ToolHandlerResult:
            require_context(context)
            client = await scoped_client()
            if client is None:
                raise _closed()
            if name == "list_sandbox_files":
                result = await list_workspace_files(args, client, workspace)
            elif name == "read_sandbox_file":
                result = await read_workspace_file(args, client, workspace)
            elif name == "delete_sandbox_file":
                given = str(args.get("path") or "").removeprefix(SANDBOX_REF_PREFIX)
                if path is None or given != path:
                    raise _closed()
                deleted, removed = await delete_workspace_file(
                    {"path": path}, client, workspace
                )
                return ToolHandlerResult(
                    {
                        "deleted": f"{SANDBOX_REF_PREFIX}{deleted}",
                        "files_removed": removed,
                    },
                    refund_quota=removed == 0,
                )
            else:
                raise _closed()
            if not await computer_grant():
                raise _closed()
            return ToolHandlerResult(result)

        return NativeToolBinding(available=computer_open, execute=execute)

    async def computer_info(
        args: dict[str, Any], context: ToolExecutionContext
    ) -> ToolHandlerResult:
        require_context(context)
        if args:
            raise _closed()
        client = await ready_client()
        if client is None:
            raise _closed()
        has_files = await populated(client)
        if not await computer_grant():
            raise _closed()
        tools = ["list_sandbox_files", "read_sandbox_file"] if has_files else []
        execution = await python_available()
        if execution:
            tools.append("run_python")
        return ToolHandlerResult(
            {
                "available": True,
                "read_only": not execution and (path is None or not has_files),
                "execution": execution,
                "network": False,
                "workspace": "本机器人、本群、当前成员的独立产物",
                "tools": tools,
            }
        )

    async def computer_ready() -> bool:
        return await ready_client() is not None

    if (client := await ready_client()) is not None:
        bindings["sandbox_info"] = NativeToolBinding(
            available=computer_ready, execute=computer_info, fields=frozenset()
        )
        if await python_available():
            bindings["run_python"] = NativeToolBinding(
                available=python_available, execute=execute_python,
                fields=frozenset({"code"}), options={"code": (code,)},
            )
        if await populated(client):
            names = ("list_sandbox_files", "read_sandbox_file")
            bindings.update({name: computer(name) for name in names})
            if path is not None:
                bindings["delete_sandbox_file"] = computer("delete_sandbox_file")
    return bindings


__all__ = ["group_actor_workspace", "media_computer_bindings"]
