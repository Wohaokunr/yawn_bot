"""Deliver an already-authorized reminder without building another scheduler."""

from __future__ import annotations

import os
import re
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar
from zoneinfo import ZoneInfo

from nonebot import get_bots, logger
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.private_chat_bridge import private_agent_config
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.yawn_telegram_adapter import Adapter

from .private_organizer import (
    cancel_reminder_for_record,
    list_reminders_for_record,
    persist_reminder,
)
from .private_scheduler import run_scoped_private_notifications
from .telegram_private_agent_identity import (
    TelegramPrivateAgentIdentity,
    resolve_telegram_private_command_actor,
)
from .telegram_private_history import TelegramTextHistoryKey
from .telegram_private_pilot_bootstrap import _configured_private_root, _settings
from .telegram_private_profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    update_telegram_reminder_record,
)
from .tool_args import ERROR_DUPLICATE, ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from datetime import datetime
    from pathlib import Path

    from .telegram_private_pilot_gate import TelegramPrivatePilotEnrollment


async def dispatch_telegram_private_reminders(
    root: Path,
    scope: TelegramTextHistoryKey,
    bot: Bot,
    now: datetime,
    still_enrolled: Callable[[], Awaitable[bool]],
) -> int:
    """Run one known Bot/native/canonical scope; never looks up other accounts."""
    if bot.self_id != str(scope.bot_id):
        return 0

    async def send(text: str) -> bool:
        try:
            receipt = await TelegramTextOutbound(bot).send_guarded_private_text(
                OutboundText(scope.actor.user, text),
                before_attempt=still_enrolled,
            )
        except (TelegramAdapterException, TelegramOutboundAuthorizationError, OSError):
            return False
        return receipt.isascii() and receipt.isdecimal() and not receipt.startswith("0")

    return await run_scoped_private_notifications(
        partial(update_telegram_reminder_record, root, scope),
        now,
        still_enrolled,
        send,
    )


_REMINDERS = "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS"
_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS_ROOT"


_REMINDER_COMMANDS = frozenset({"/定时提醒", "/提醒"})
_REMINDER_FORMAT = re.compile(
    r"创建\s+([^|]+)\|\s*一次\s+"
    r"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2})\s*\|([^|]+)"
)
_REMINDER_HELP = (
    "用法：/提醒 创建 名称 | 一次 2099-01-02 08:00 | 提醒内容（北京时间）；"
    "用 /提醒 列表查看，或用 /提醒 取消 编号。"
)
_MAX_RECENT_REQUESTS = 64
_MAX_LIST_ITEMS = 12
_CANCEL = re.compile(r"取消 +([1-9][0-9]{0,11})")
_MAX_TITLE = 40
_MAX_CONTENT = 120
_BEIJING = ZoneInfo("Asia/Shanghai")
_Result = TypeVar("_Result")


def is_reminder_command(text: str) -> bool:
    words = text.split(maxsplit=1)
    return bool(words and words[0] in _REMINDER_COMMANDS)


def reminder_root(environ: Mapping[str, str]) -> Path | None:
    if (
        environ.get(_REMINDERS) != "1"
        or not private_agent_config.private_agent_proactive
        or not _settings(environ).outbound_enabled
    ):
        return None
    return _configured_private_root(environ, _ROOT)


def list_telegram_private_reminders(root: Path, scope: TelegramTextHistoryKey) -> str:
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.REMINDERS)
    if record is None or not isinstance(record.get("reminders"), list):
        return "没有可读取的私聊提醒。"
    listing = list_reminders_for_record(record)
    if not listing["total"]:
        return "没有待发的私聊提醒。"
    lines = ["你的私聊提醒（北京时间）："]
    for reminder in listing["reminders"][:_MAX_LIST_ITEMS]:
        label = reminder.get("title") or reminder["content"]
        lines.append(f"#{reminder['id']} {reminder['due']}　{label}")
    if listing["total"] > _MAX_LIST_ITEMS:
        lines.append(f"共 {listing['total']} 条，仅显示前 {_MAX_LIST_ITEMS} 条。")
    return "\n".join(lines)


def _create_telegram_private_reminder(
    root: Path,
    scope: TelegramTextHistoryKey,
    text: str,
    message_id: int,
    now: datetime,
) -> str:
    """Create an explicit private one-shot notification with original QQ rules."""
    tail = text.split(maxsplit=1)[1:]
    match = _REMINDER_FORMAT.fullmatch(tail[0]) if tail else None
    if not match or message_id <= 0 or not text.isprintable():
        return _REMINDER_HELP
    title, at, content = (value.strip() for value in match.groups())
    if not (0 < len(title) <= _MAX_TITLE and 0 < len(content) <= _MAX_CONTENT):
        return _REMINDER_HELP

    def update(change: Callable[[dict[str, Any]], _Result], /) -> _Result:
        def deduplicate(record: dict[str, Any]) -> _Result:
            recent = record.setdefault("telegram_request_ids", [])
            if message_id in recent:
                msg = "这条消息已经设置过提醒，没有重复添加。"
                raise ToolError(msg, code=ERROR_DUPLICATE)
            result = change(record)
            record["telegram_request_ids"] = [*recent, message_id][
                -_MAX_RECENT_REQUESTS:
            ]
            return result

        return update_telegram_reminder_record(root, scope, deduplicate)

    if now.tzinfo is not None:
        now = now.astimezone(_BEIJING).replace(tzinfo=None)
    try:
        result = persist_reminder(
            update,
            {"at": at, "title": title, "content": content, "mode": "notify"},
            now,
        )
    except ToolError as exc:
        return str(exc)
    except (OSError, ValueError):
        return "提醒未保存，请稍后再试。"
    due = result["scheduled"]["due"]
    if result.get("reused"):
        return f"已有同样的提醒：{due}。"
    return f"已设置提醒：{due}（北京时间）。"


def _cancel_telegram_private_reminder(
    root: Path, scope: TelegramTextHistoryKey, item_id: int
) -> str:
    try:
        result = update_telegram_reminder_record(
            root,
            scope,
            partial(cancel_reminder_for_record, item_id=item_id, unclaimed_only=True),
        )
    except ToolError as exc:
        return str(exc)
    except (OSError, ValueError):
        return "未能取消提醒，请稍后再试。"
    return f"已取消提醒 #{result['cancelled']}。"


def handle_telegram_private_reminder(
    root: Path, scope: TelegramTextHistoryKey, text: str, message_id: int, now: datetime
) -> str:
    tail = text.split(maxsplit=1)[1:]
    if tail == ["列表"]:
        return list_telegram_private_reminders(root, scope)
    if tail and (cancel := _CANCEL.fullmatch(tail[0])) is not None:
        return _cancel_telegram_private_reminder(root, scope, int(cancel[1]))
    return _create_telegram_private_reminder(root, scope, text, message_id, now)


async def _permitted(
    scope: TelegramTextHistoryKey, bot: Bot, entry: TelegramPrivatePilotEnrollment
) -> bool:
    settings = _settings(os.environ)
    if (
        os.environ.get(_REMINDERS) != "1"
        or not private_agent_config.private_agent_proactive
        or not settings.active
        or not settings.outbound_enabled
        or entry not in (settings.enrollment or ())
        or get_bots().get(entry.bot_id) is not bot
    ):
        return False
    try:
        async with get_session() as session:
            if not await telegram_private_allowed(
                session, scope.bot_id, int(entry.user_id)
            ):
                return False
            user = scope.actor.user
            actor = await resolve_telegram_private_command_actor(
                CommandActor(user, user), session
            )
            return actor == scope.actor
    except SQLAlchemyError:
        return False


async def run_configured_telegram_private_reminders(now: datetime) -> int:
    """Consume only configured scopes from the original private scheduler tick."""
    if os.environ.get(_REMINDERS) != "1":
        return 0
    settings = _settings(os.environ)
    root = _configured_private_root(os.environ, _ROOT)
    if not settings.active or not settings.outbound_enabled or root is None:
        return 0
    sent = 0
    bots = get_bots()
    for entry in settings.enrollment or ():
        bot = bots.get(entry.bot_id)
        if not isinstance(bot, Bot) or not isinstance(bot.adapter, Adapter):
            continue
        user = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, entry.user_id)
        scope = TelegramTextHistoryKey(
            int(entry.bot_id), TelegramPrivateAgentIdentity(user, entry.storage_user_id)
        )
        guard = partial(_permitted, scope, bot, entry)
        if not await guard():
            continue
        existing = read_telegram_private_record(
            root, scope, TelegramPrivateRecord.REMINDERS
        )
        if existing is None or not existing.get("reminders"):
            continue
        try:
            sent += await dispatch_telegram_private_reminders(
                root, scope, bot, now, guard
            )
        except (OSError, ValueError):
            logger.warning("Telegram 私聊提醒记录不可用")
    return sent
