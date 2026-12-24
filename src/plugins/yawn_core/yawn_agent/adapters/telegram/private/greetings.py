"""Telegram 授权范围内的早安、生日、倒数日和签到提醒。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.checkin_service import checkin_overview
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.private_chat_bridge import private_turn_lock
from src.plugins.yawn_core.yawn_agent.context.models import as_beijing
from src.plugins.yawn_core.yawn_agent.private.proactive.gates import (
    agent_on,
    clock_from,
    contact_block,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.greetings import (
    DAY_EVENT_HOUR,
    GreetingPlan,
    plan_greetings,
    too_soon,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

from .countdowns import approved_telegram_countdown_notices
from .delivery import send_telegram_text
from .personal import (
    authorized_telegram_checkin_group,
    group_target_for,
)
from .profile import (
    TelegramPrivateRecord,
    _update_scoped_record,
    read_telegram_private_record,
    telegram_greeting_preferences,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime
    from pathlib import Path

    from nonebot.adapters.telegram import Bot

    from .history import TelegramTextHistoryKey


_DeliveryBasis = tuple[dict[str, Any], list[dict[str, Any]]]


async def _checkin_status(
    bot: Bot,
    scope: TelegramTextHistoryKey,
    now: datetime,
) -> tuple[int, int, bool] | None:
    native = group_target_for(bot)
    if native is None:
        return None
    try:
        async with get_session() as db:
            group = await authorized_telegram_checkin_group(db, scope, native)
            statuses = await checkin_overview(
                db,
                scope.actor.storage_user_id,
                group_ids=[group.group_id],
                now=now,
                platform=Platform.TELEGRAM,
            )
    except (SQLAlchemyError, ToolError):
        return None
    if group_target_for(bot) != native:
        return None
    for row in statuses:
        if row.group_id == group.group_id:
            return native, group.group_id, not row.checked_today
    return None


def _basis(
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    record: dict[str, Any],
) -> _DeliveryBasis:
    countdowns = (
        approved_telegram_countdown_notices(root, scope, now)
        if now.hour >= DAY_EVENT_HOUR
        else []
    )
    return telegram_greeting_preferences(record), countdowns


def _preview(
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    profile: dict[str, Any] | None = None,
) -> tuple[_DeliveryBasis, GreetingPlan]:
    if profile is None:
        profile = (
            read_telegram_private_record(root, scope, TelegramPrivateRecord.PROFILE)
            or {}
        )
    prefs, countdowns = basis = _basis(root, scope, now, profile)
    flags = profile.get("greeting_flags", {})
    if not isinstance(flags, dict) or not isinstance(
        flags.get("countdown_sent", {}), dict
    ):
        msg = "Invalid greeting flags"
        raise OSError(msg)
    record = {"prefs": prefs, "flags": flags, "countdowns": countdowns}
    if too_soon(record, now):
        return basis, GreetingPlan()
    return basis, plan_greetings(scope.actor.storage_user_id, record, now)


async def dispatch_telegram_private_greetings(
    root: Path,
    scope: TelegramTextHistoryKey,
    bot: Bot,
    now: datetime,
    allowed: Callable[[], Awaitable[bool]],
) -> int:
    if (
        not agent_on()
        or bot.self_id != str(scope.bot_id)
        or private_turn_lock(scope).busy()
        or not await allowed()
    ):
        return 0
    local_now = as_beijing(now)
    clock = clock_from(local_now)
    basis, plan = await asyncio.to_thread(_preview, root, scope, local_now)
    if not plan.texts and not plan.checkin:
        return 0
    target = await _checkin_status(bot, scope, local_now) if plan.checkin else None
    missing = int(target[2]) if target is not None else None

    async def current() -> bool:
        if not await allowed():
            return False
        fresh, _ = await asyncio.to_thread(_preview, root, scope, clock())
        at = clock()
        return (
            agent_on()
            and at.date() == local_now.date()
            and fresh == basis
            and not contact_block(
                fresh[0],
                at,
                paused=False,
                busy=private_turn_lock(scope).busy(),
            )
        )

    def claim(profile: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        at = clock()
        if _preview(root, scope, at, profile) != (basis, plan):
            return profile, []
        lines = plan.claim(profile.setdefault("greeting_flags", {}), at, missing)
        return profile, lines

    if (not plan.texts and missing is None) or not await current():
        return 0
    texts = await asyncio.to_thread(
        _update_scoped_record,
        root,
        scope,
        TelegramPrivateRecord.PROFILE,
        {"persona": {}, "preferences": {}},
        claim,
    )

    async def before_attempt() -> bool:
        if missing and (
            not await current() or await _checkin_status(bot, scope, clock()) != target
        ):
            return False
        return await current()

    status = (
        await send_telegram_text(
            bot,
            scope,
            "\n".join(texts),
            before_attempt,
        )
        if texts
        else None
    )
    return int(status == "sent")
