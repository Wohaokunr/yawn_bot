"""Telegram room bindings for QQ stickers and scoped virtual computer file tools.

An operator-provisioned sticker index belongs to one bot/room. Computer outputs
belong to one bot, room *and* actor. Neither port consults QQ or private data.
"""

from __future__ import annotations

import hashlib
import os
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.platform.identity import Platform

from . import sandbox_policy
from .sandbox_client import SandboxClient, SandboxError
from .sandbox_inbox import Attachment as InboxAttachment
from .sandbox_refs import SANDBOX_REF_PREFIX, parse_sandbox_ref
from .telegram_group_inbox import group_inbox_binding
from .telegram_group_stickers import STICKERS, group_sticker_bindings
from .tool_args import ERROR_PERMISSION, ToolError
from .tool_execution import ToolHandlerResult
from .tool_handlers.sandbox import (
    delete_workspace_file,
    list_workspace_files,
    read_workspace_file,
)
from .tool_support import _tool_result_limit

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .tool_execution import NativeToolBinding, ToolExecutionContext

SANDBOX = "TELEGRAM_GROUP_AGENT_SANDBOX"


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
        return parse_sandbox_ref(
            SANDBOX_REF_PREFIX + raw.removeprefix(SANDBOX_REF_PREFIX)
        )
    except ValueError:
        return None


async def media_computer_bindings(  # noqa: C901, PLR0913, PLR0915 - bind scoped ports once per admitted turn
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

    from .tool_execution import NativeToolBinding

    bindings: dict[str, NativeToolBinding] = {}

    def require_context(context: ToolExecutionContext) -> None:
        if (context.group_id, context.actor_user_id) != (group_id, user_id):
            raise _closed()

    if os.getenv(STICKERS) == "1":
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

    if os.getenv(SANDBOX) != "1":
        return bindings

    workspace = group_actor_workspace(
        native_bot, room, actor, bot_key=bot_id, room_key=group_id, actor_key=user_id
    )

    async def computer_grant() -> bool:
        if os.getenv(SANDBOX) != "1" or not await allowed():
            return False
        settings = sandbox_policy.load_settings()
        # No exact-room admin attestation in this port. Never fall back to QQ
        # or assume a Telegram actor is an administrator.
        return (
            settings.enabled
            and settings.group_open(group_id)
            and not settings.admin_only
        )

    async def scoped_client() -> SandboxClient | None:
        if not await computer_grant():
            return None
        client = SandboxClient()
        try:
            await sandbox_policy.require_offline_private_runner(client)
            # A missing workspace lists as empty. Only an operator-populated
            # workspace is useful here; never create one or enumerate others.
            contents = await client.list_files(workspace, limit=1)
        except (sandbox_policy.SandboxPolicyError, SandboxError):
            return None
        if (
            not isinstance(contents, dict)
            or not contents.get("items")
            or not await computer_grant()
        ):
            return None
        return client

    async def computer_open() -> bool:
        return await scoped_client() is not None

    native_text = (request_text or incoming.text).strip()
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

        if native_text == "文件入箱" and len(incoming.attachments) == 1:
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
                result = {
                    "available": True,
                    "read_only": path is None,
                    "execution": False,
                    "network": False,
                    "workspace": "本机器人、本群、当前成员的独立产物",
                    "tools": ["list_sandbox_files", "read_sandbox_file"],
                }
            if not await computer_grant():
                raise _closed()
            return ToolHandlerResult(result)

        return NativeToolBinding(available=computer_open, execute=execute)

    if await computer_open():
        names = ("list_sandbox_files", "read_sandbox_file", "sandbox_info")
        bindings.update({name: computer(name) for name in names})
        if path is not None:
            bindings["delete_sandbox_file"] = computer("delete_sandbox_file")
    return bindings


__all__ = ["group_actor_workspace", "media_computer_bindings"]
