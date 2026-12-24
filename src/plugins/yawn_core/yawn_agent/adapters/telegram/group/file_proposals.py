# ruff: noqa: TID252
"""Same-room confirmation for named fixed offline QQ file operations."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot import on_message
from nonebot.adapters.telegram import Bot  # noqa: TC002 - matcher injection
from nonebot.adapters.telegram.event import GroupMessageEvent  # noqa: TC002
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot.rule import Rule
from nonebot_plugin_orm import get_session

from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.platform.telegram import parse_telegram_command
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.plugins.yawn_core.telegram_group import _GROUP_ROUTE_KEY
from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
from src.plugins.yawn_core.yawn_agent.private.computer import (
    confirmed_telegram_text_ref,
)
from src.plugins.yawn_core.yawn_agent.sandbox import policy as sandbox_policy
from src.plugins.yawn_core.yawn_agent.sandbox.client import SandboxClient, SandboxError
from src.plugins.yawn_core.yawn_agent.sandbox.refs import SANDBOX_REF_PREFIX
from src.plugins.yawn_core.yawn_agent.schedule.hub import confirm_seconds
from src.plugins.yawn_core.yawn_agent.schedule.wake import in_scheduled_wake
from src.plugins.yawn_core.yawn_agent.tools.execution import (
    NativeToolBinding,
    ToolExecutionContext,
    ToolHandlerResult,
)
from src.plugins.yawn_core.yawn_agent.tools.registry import (
    NATIVE_FILE_PROPOSAL_TOOL,
    allowlist_covers,
)
from src.yawn_telegram_adapter import Adapter

from ..file_grants import approved_telegram_file_kit
from ..private import file_organizer as organizer
from .capture import group_agent_admission
from .file_catalog import named_document
from .manage import _original, matches_group_preview
from .media_computer_ports import (
    SANDBOX,
    SANDBOX_FILE_PROPOSALS,
    group_actor_workspace,
    read_group_sandbox_document,
    run_group_file_kit,
    send_group_sandbox_document,
)
from .member import current_group_member

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.plugins.yawn_core.platform.message import IncomingMessage

_SCOPE = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class _Document:
    path: str
    digest: str


@dataclass(frozen=True, slots=True)
class _Proposal:
    scope: _SCOPE
    source: str | _Document | organizer._Proposal
    receipt: int
    expires: float


_pending: dict[tuple[str, int, int], _Proposal] = {}


def _command(bot: Bot, event: GroupMessageEvent) -> str | None:
    if os.getenv(SANDBOX_FILE_PROPOSALS) != "1":
        return None
    incoming = _original(event)
    parsed = parse_telegram_command(incoming.text, bot.username) if incoming else None
    return parsed[1] if parsed and parsed[0] == "/群电脑" else None


def _matches(bot: Bot, event: GroupMessageEvent) -> bool:
    return _command(bot, event) is not None


_commands = on_message(
    rule=Rule(_matches), priority=3, block=True, state={_GROUP_ROUTE_KEY: True},
)


async def _admit(bot: Bot, event: GroupMessageEvent) -> _SCOPE | None:
    if (
        os.getenv(SANDBOX_FILE_PROPOSALS) != "1" or os.getenv(SANDBOX) != "1"
        or not isinstance(bot.adapter, Adapter)
        or not bot.adapter.allows_group_dialogue(bot, event.chat.id)
        or event.sender_chat is not None or event.from_.is_bot
        or getattr(event, "edit_date", None) is not None
        or (incoming := _original(event)) is None
    ):
        return None
    try:
        member = await current_group_member(bot, event.chat.id, event.from_.id)
        if (
            member is None or member.user.is_bot
            or member.status not in {"creator", "administrator"}
        ):
            return None
        async with get_session() as db:
            admission = await group_agent_admission(
                db, incoming, bot_id=int(bot.self_id),
            )
    except (TelegramAdapterException, TimeoutError):
        return None
    settings = sandbox_policy.load_settings()
    return (
        admission[:3] if admission and settings.enabled
        and settings.group_open(admission[1]) else None
    )


def _key(bot: Bot, event: GroupMessageEvent) -> tuple[str, int, int]:
    return bot.self_id, event.chat.id, event.from_.id


async def _preview(
    bot: Bot, event: GroupMessageEvent, scope: _SCOPE, source: str,
    guard: Callable[[], Awaitable[bool]],
) -> str:
    kit = approved_telegram_file_kit(source, allow_excel=True, allow_pdf=True)
    if kit is None or not isinstance(bot.adapter, Adapter):
        return "请指定本人本群收件箱里的文件，以及支持的原 QQ 文件能力。"
    text = (
        f"群电脑提案：原 QQ {kit['capability']}\n"
        f"参数：{json.dumps(kit['args'], ensure_ascii=False)}\n"
        "不联网、不修改原文件，生成的附件会发回本群。"
        "请本人回复这条预览并发送 /群电脑 确认。"
    )
    return await _record_preview(bot, event, scope, source, text=text, guard=guard)


async def _record_preview(  # noqa: PLR0913 - preview scope, payload and live authorization
    bot: Bot, event: GroupMessageEvent, scope: _SCOPE,
    source: str | _Document | organizer._Proposal,
    *, text: str, guard: Callable[[], Awaitable[bool]],
) -> str:
    if not isinstance(bot.adapter, Adapter):
        return "没有确认预览已送达，未运行。"
    receipt = await bot.adapter.send_guarded_group_agent_text(
        bot, chat_id=event.chat.id, text=text, before_attempt=guard,
        verify_sent_text=True,
    )
    if receipt is None or receipt <= event.message_id:
        return "没有确认预览已送达，未运行。"
    now = time.monotonic()
    for key in [key for key, item in _pending.items() if item.expires <= now]:
        del _pending[key]
    key = _key(bot, event)
    if key not in _pending or _pending[key].receipt < receipt:
        _pending[key] = _Proposal(scope, source, receipt, now + confirm_seconds())
    return ""


def _workspace(bot: Bot, event: GroupMessageEvent, scope: _SCOPE) -> str:
    return group_actor_workspace(
        int(bot.self_id), event.chat.id, event.from_.id, bot_key=scope[2],
        room_key=scope[1], actor_key=scope[0],
    )


async def _organize(
    bot: Bot, event: GroupMessageEvent, scope: _SCOPE, argument: str,
    guard: Callable[[], Awaitable[bool]],
) -> str:
    action, _, source = argument.partition(" ")
    ops = organizer._transfers(action, source.strip())
    if len(ops) != 1 or not await guard():
        return "请指定本人本群的单个文件，目标限 out/ 下，不能覆盖。"
    proposed = await organizer._preview(
        SandboxClient(), _workspace(bot, event, scope), ops, guard,
        group=(scope[1], scope[0]),
    )
    if proposed is None or not await guard():
        return ""
    return await _record_preview(
        bot, event, scope, proposed,
        text=organizer._preview_text(proposed, in_group=True),
        guard=guard,
    )


async def _can_send_file(group_id: int) -> bool:
    async with get_session() as db:
        config = await db.get(GroupAgentConfig, group_id)
        return config is not None and allowlist_covers(
            "send_file", set(config.tool_allowlist or []),
        )


async def _read_document(
    bot: Bot, event: GroupMessageEvent, scope: _SCOPE, path: str,
) -> bytes | None:
    actor_key, room_key, bot_key = scope
    workspace = group_actor_workspace(
        int(bot.self_id), event.chat.id, event.from_.id,
        bot_key=bot_key, room_key=room_key, actor_key=actor_key,
    )
    return await read_group_sandbox_document(SandboxClient(), workspace, path)


async def _deliver_document(
    bot: Bot, event: GroupMessageEvent, scope: _SCOPE, document: _Document,
    guard: Callable[[], Awaitable[bool]],
) -> str:
    async def current() -> bool:
        return await guard() and await _can_send_file(scope[1])

    if not await current():
        return "not_sent"
    data = await _read_document(bot, event, scope, document.path)
    if data is None or hashlib.sha256(data).hexdigest() != document.digest:
        return "not_sent"
    sent = await send_group_sandbox_document(
        bot, room=event.chat.id, path=document.path, data=data, current=current,
    )
    return str(sent["status"])


async def _confirm(
    bot: Bot, event: GroupMessageEvent, scope: _SCOPE,
    guard: Callable[[], Awaitable[bool]],
) -> str:
    key = _key(bot, event)
    pending = _pending.get(key)
    if (
        pending is None or pending.scope != scope or pending.expires <= time.monotonic()
        or not matches_group_preview(bot, event, pending.receipt)
    ):
        return "请本人回复最新的群电脑预览再确认。"
    del _pending[key]
    from src.plugins.yawn_core.yawn_agent.group.dialogue import group_lock

    user_key, room_key, bot_key = scope
    async with group_lock(room_key, bot_key):
        try:
            if isinstance(pending.source, organizer._Proposal):
                return await organizer._apply(
                    SandboxClient(), _workspace(bot, event, scope),
                    pending.source, guard, group=(room_key, user_key),
                )
            if isinstance(pending.source, _Document):
                result = await asyncio.wait_for(
                    _deliver_document(bot, event, scope, pending.source, guard),
                    timeout=120,
                )
            else:
                result = await asyncio.wait_for(
                    run_group_file_kit(
                        bot, room=event.chat.id, actor=event.from_.id, bot_key=bot_key,
                        source=pending.source, scheduled=False, current=guard,
                        context=ToolExecutionContext(
                            bot, room_key, user_key, None,
                            BotGroupCapabilities(
                                role="admin", can_manage=False, actions=frozenset(),
                            ),
                        ),
                    ),
                    timeout=120,
                )
        except (TelegramAdapterException, TelegramRateLimitError, TimeoutError):
            result = "unconfirmed"
    return {
        "sent": "", "disabled": "",
        "not_sent": "这次没有交付文件，未自动重跑。",
        "unconfirmed": "附件送达状态无法确认，没有自动重发。",
    }[result]


_INTENT_BOUNDARY = r"""\s`'"<>，。？！、；："""
_INTENT_FILE = re.compile(
    rf"sandbox:inbox/[^{_INTENT_BOUNDARY}]+?\.(?:csv|xlsx|pdf|png|jpe?g)(?=$|[{_INTENT_BOUNDARY}])",
    re.IGNORECASE,
)


def _explicit_file_request(request_text: str) -> tuple[str, str, str | None] | None:
    refs = _INTENT_FILE.findall(request_text)
    if len(refs) == 1 and refs[0].casefold().endswith(".pdf"):
        match = re.fullmatch(
            r"(?:请)?(?:把|将)\s*`?" + re.escape(refs[0])
            + r"`?\s*的第\s*([0-9,-]{1,127})\s*页\s*另存为\s*PDF[。！! ]*",
            request_text.strip(), re.IGNORECASE,
        )
        if match:
            source = json.dumps({
                "capability": "pdf.extract_pages",
                "args": {"path": refs[0], "pages": match[1]},
            })
            if approved_telegram_file_kit(source, allow_pdf=True):
                return "pdf.extract_pages", refs[0], match[1]
        return None
    if len(refs) == 1 and refs[0].casefold().endswith((".png", ".jpg", ".jpeg")):
        explicit = re.fullmatch(
            r"(?:请)?(?:去掉|清除)\s*`?" + re.escape(refs[0])
            + r"`?\s*的(?:EXIF|元数据)[。！! ]*",
            request_text.strip(), re.IGNORECASE,
        )
        source = json.dumps({
            "capability": "image.strip_exif", "args": {"path": refs[0]},
        })
        return (
            ("image.strip_exif", refs[0], None)
            if explicit and approved_telegram_file_kit(source) else None
        )
    if len(refs) == 1 and refs[0].casefold().endswith(".xlsx"):
        explicit = re.fullmatch(
            r"(?:请)?(?:把|将)\s*`?" + re.escape(refs[0])
            + r"`?\s*(?:的第一张表)?(?:转成|转换成|转为|转换为|导出为)\s*CSV[。！! ]*",
            request_text.strip(), re.IGNORECASE,
        )
        source = json.dumps({
            "capability": "doc.xlsx_to_csv", "args": {"path": refs[0]},
        })
        return (
            ("doc.xlsx_to_csv", refs[0], None)
            if explicit and approved_telegram_file_kit(source, allow_excel=True)
            else None
        )
    lowered = request_text.casefold()
    chart = any(word in lowered for word in ("作图", "画图", "图表", "折线", "柱状"))
    convert = "xlsx" in lowered or "excel" in lowered or "转表格" in lowered
    if (
        len(refs) != 1 or chart == convert
        or confirmed_telegram_text_ref(refs[0]) is None
    ):
        return None
    return ("data.chart" if chart else "doc.csv_to_xlsx"), refs[0], None


def file_proposal_bindings(  # noqa: PLR0913 - bound original sender and room
    *, bot: Bot, event: GroupMessageEvent, incoming: IncomingMessage,
    group_id: int, user_id: int, bot_id: int,
    allowed: Callable[[], Awaitable[bool]], request_text: str,
) -> dict[str, NativeToolBinding]:
    if (
        incoming.forwarded
        or os.getenv(SANDBOX_FILE_PROPOSALS) != "1"
        or incoming.message_id != str(event.message_id)
        or not incoming.text.rstrip().endswith(request_text.strip())
        or _original(event) is None or in_scheduled_wake()
    ):
        return {}
    scope = (user_id, group_id, bot_id)
    used = False

    async def current() -> bool:
        return (
            not in_scheduled_wake() and await allowed()
            and await _admit(bot, event) == scope
        )

    if document := named_document(request_text):
        ref, name = document
        return _document_binding(bot, event, scope, ref, name=name, guard=current)
    request = _explicit_file_request(request_text)
    if request is None:
        return {}
    capability, ref, pages = request

    async def propose(
        args: dict[str, object], ctx: ToolExecutionContext,
    ) -> ToolHandlerResult:
        nonlocal used
        if (
            used or ctx.group_id != group_id or ctx.actor_user_id != user_id
            or not await current() or used
        ):
            raise PermissionError("本轮没有可替代或重复使用的群电脑提案权限。")
        source = json.dumps(args, ensure_ascii=False)
        kit = approved_telegram_file_kit(source, allow_excel=True, allow_pdf=True)
        if (
            kit is None or kit["capability"] != capability
            or kit["args"]["path"] != ref or kit["args"].get("pages") != pages
        ):
            message = "只能提议本轮本人指定的一项原 QQ 能力和文件。"
            raise PermissionError(message)
        used = True
        error = await _preview(bot, event, scope, source, current)
        return ToolHandlerResult({
            "proposed": not error, "executed": False,
            "requires_user_confirmation": not error,
            **({"detail": error} if error else {}),
        })

    fixed_args = f"path 必须是 {ref}"
    if pages is not None:
        fixed_args += f"，pages 必须是 {pages}"

    return {NATIVE_FILE_PROPOSAL_TOOL.name: NativeToolBinding(
        current, propose, propose_only=True, fields=frozenset({"capability", "args"}),
        options={"capability": (capability,)},
        property_overrides={"args": {
            "type": "object",
            "description": f"{fixed_args}。只提议，不会直接执行。",
        }},
    )}


def _document_binding(  # noqa: PLR0913 - fixed file, scope and authorization
    bot: Bot, event: GroupMessageEvent, scope: _SCOPE, ref: str, *, name: str,
    guard: Callable[[], Awaitable[bool]],
) -> dict[str, NativeToolBinding]:
    path = ref.removeprefix(SANDBOX_REF_PREFIX)
    used = False

    async def available() -> bool:
        return not used and await guard() and await _can_send_file(scope[1])

    async def propose(
        args: dict[str, object], ctx: ToolExecutionContext,
    ) -> ToolHandlerResult:
        nonlocal used
        if (
            (ctx.actor_user_id, ctx.group_id) != scope[:2]
            or args != {"file": ref, "name": name} or not await available() or used
        ):
            raise PermissionError("只能提议本人明确指定的群电脑文件。")
        used = True

        async def current() -> bool:
            return await guard() and await _can_send_file(scope[1])

        data = await _read_document(bot, event, scope, path)
        error = "没有找到可交付的指定文件。"
        if data is not None and await current():
            source = _Document(path, hashlib.sha256(data).hexdigest())
            error = await _record_preview(
                bot, event, scope, source,
                text=f"群文件发送提案：{ref}（{len(data)} 字节），仅发送给本群。"
                "请本人回复这条预览并发送 /群电脑 确认。",
                guard=current,
            )
        return ToolHandlerResult({
            "proposed": not error, "executed": False,
            "requires_user_confirmation": not error,
            **({"detail": error} if error else {}),
        })

    return {"send_file": NativeToolBinding(
        available, propose, propose_only=True, fields=frozenset({"file", "name"}),
        options={"file": (ref,), "name": (name,)},
    )}


@_commands.handle()
async def _handle(bot: Bot, event: GroupMessageEvent) -> None:
    argument = _command(bot, event)
    scope = await _admit(bot, event)
    adapter = bot.adapter
    if argument is None or scope is None or not isinstance(adapter, Adapter):
        return

    async def allowed() -> bool:
        return await _admit(bot, event) == scope

    try:
        if argument == "确认":
            reply = await _confirm(bot, event, scope, allowed)
        elif argument.partition(" ")[0] in organizer.OPERATIONS - {organizer.CONFIRM}:
            reply = await _organize(bot, event, scope, argument, allowed)
        elif argument.startswith("提案 "):
            reply = await _preview(
                bot, event, scope, argument.removeprefix("提案 ").strip(), allowed,
            )
        else:
            reply = (
                "用法：/群电脑 提案 文件能力 JSON；或新建目录、复制、移动、改名。"
                "例：/群电脑 复制 sandbox:inbox/原件 -> sandbox:out/资料/副本。"
                "回复预览用 /群电脑 确认。"
            )
        if reply:
            await adapter.send_guarded_group_agent_text(
                bot, chat_id=event.chat.id, text=reply, before_attempt=allowed,
            )
    except (
        TelegramAdapterException, TelegramOutboundAuthorizationError,
        TelegramRateLimitError, SandboxError, sandbox_policy.SandboxPolicyError,
    ):
        return
