"""Use the QQ notification planner for opted-in Telegram private messages."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.checkin_service import checkin_overview
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)

from .context import as_beijing
from .private_organizer import in_quiet_hours
from .private_scheduler import DAY_EVENT_HOUR, checkin_nudge_text, plan_user
from .telegram_private_countdowns import approved_telegram_countdown_notices
from .telegram_private_personal import (
    authorized_telegram_checkin_group,
    group_target_for,
)
from .telegram_private_profile import (
    TelegramPrivateRecord,
    _update_scoped_record,
    read_telegram_private_record,
    telegram_greeting_preferences,
)
from .tool_args import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime
    from pathlib import Path

    from nonebot.adapters.telegram import Bot

    from .telegram_private_history import TelegramTextHistoryKey


_DeliveryBasis = tuple[dict[str, Any], list[dict[str, Any]]]


class _Notices(NamedTuple):
    texts: list[str]
    checkin: bool = False


async def _unchecked_bound_group(
    bot: Bot, scope: TelegramTextHistoryKey, now: datetime,
) -> tuple[int, int] | None:
    native = group_target_for(bot)
    if native is None:
        return None
    try:
        async with get_session() as db:
            group = await authorized_telegram_checkin_group(db, scope, native)
            statuses = await checkin_overview(
                db, scope.actor.storage_user_id, group_ids=[group.group_id],
                now=now, platform=Platform.TELEGRAM,
            )
    except (SQLAlchemyError, ToolError):
        return None
    if group_target_for(bot) == native and any(
        row.group_id == group.group_id and not row.checked_today for row in statuses
    ):
        return native, group.group_id
    return None


def _basis(
    root: Path, scope: TelegramTextHistoryKey, now: datetime,
    record: dict[str, Any],
) -> _DeliveryBasis:
    countdowns = (
        approved_telegram_countdown_notices(root, scope, now)
        if now.hour >= DAY_EVENT_HOUR else []
    )
    return telegram_greeting_preferences(record), countdowns


def _read_basis(
    root: Path, scope: TelegramTextHistoryKey, now: datetime,
) -> _DeliveryBasis:
    profile = read_telegram_private_record(root, scope, TelegramPrivateRecord.PROFILE)
    return _basis(root, scope, now, profile or {})


def _claim(
    root: Path, scope: TelegramTextHistoryKey, now: datetime,
) -> tuple[_Notices, _DeliveryBasis]:
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.PROFILE)
    record = record or {}
    prefs, countdowns = basis = _basis(root, scope, now, record)
    if not countdowns and not any(
        prefs.get(key) for key in ("morning_greeting", "birthday", "checkin_nudge")
    ):
        return _Notices([]), basis

    def plan(current: dict[str, Any]) -> tuple[dict[str, Any], _Notices]:
        flags = current.get("greeting_flags")
        if flags is not None and not isinstance(flags, dict):
            msg = "Invalid greeting flags"
            raise OSError(msg)
        snapshot = dict(flags or {})
        delivered = snapshot.get("countdown_sent", {})
        if not isinstance(delivered, dict):
            msg = "Invalid countdown delivery flags"
            raise OSError(msg)
        snapshot["countdown_sent"] = dict(delivered)
        greeting = {
            "flags": snapshot, "prefs": prefs,
            "user_id": scope.actor.storage_user_id, "countdowns": countdowns,
        }
        messages, pending = plan_user(greeting, now, proactive_ok=True)
        notices = _Notices(messages, "checkin_nudge" in pending)
        return {**current, "greeting_flags": greeting["flags"]}, notices

    # Most ticks are not due; only commit an actual claim.
    _, preview = plan(record)
    if not preview.texts and not preview.checkin:
        return _Notices([]), basis

    def confirm(current: dict[str, Any]) -> tuple[dict[str, Any], _Notices]:
        if _basis(root, scope, now, current) != basis:
            return current, _Notices([])
        return plan(current)

    return _update_scoped_record(
        root, scope, TelegramPrivateRecord.PROFILE,
        {"persona": {}, "preferences": {}}, confirm,
    ), basis


async def dispatch_telegram_private_greetings(
    root: Path, scope: TelegramTextHistoryKey, bot: Bot, now: datetime,
    allowed: Callable[[], Awaitable[bool]],
) -> int:
    if bot.self_id != str(scope.bot_id) or not await allowed():
        return 0
    start = time.monotonic()
    local_now = as_beijing(now)
    notices, basis = await asyncio.to_thread(_claim, root, scope, local_now)

    async def current() -> bool:
        if not await allowed():
            return False
        current_time = local_now + timedelta(seconds=time.monotonic() - start)
        if current_time.date() != local_now.date():
            return False
        fresh = await asyncio.to_thread(_read_basis, root, scope, local_now)
        return fresh == basis and not in_quiet_hours(fresh[0], current_time)

    outbound = TelegramTextOutbound(bot)

    async def send(text: str, guard: Callable[[], Awaitable[bool]]) -> int:
        try:
            receipt = await outbound.send_guarded_private_text(
                OutboundText(scope.actor.user, text), before_attempt=guard,
            )
        except (TelegramAdapterException, TelegramOutboundAuthorizationError, OSError):
            # QQ marks before sending; an uncertain receipt must not duplicate.
            return 0
        return int(
            receipt.isascii() and receipt.isdecimal() and not receipt.startswith("0")
        )

    sent = 0
    for text in notices.texts:
        sent += await send(text, current)
    if notices.checkin and await current() and (
        target := await _unchecked_bound_group(bot, scope, local_now)
    ):
        async def checkin_current() -> bool:
            return (
                await current()
                and await _unchecked_bound_group(bot, scope, local_now) == target
                and await current()
            )

        sent += await send(checkin_nudge_text(1), checkin_current)
    return sent
