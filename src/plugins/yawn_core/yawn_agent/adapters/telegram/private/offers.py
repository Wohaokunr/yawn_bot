# ruff: noqa: PLR0913
"""Telegram 只在已授权的本 Bot 会话中，从其原生提醒中提议。"""

from __future__ import annotations

import asyncio
import os
from collections import OrderedDict
from functools import partial
from typing import TYPE_CHECKING, Any

from nonebot import get_bots
from nonebot.adapters import (
    Bot as BaseBot,  # noqa: TC002 - NoneBot 在运行期解析类型
)
from nonebot.adapters import (
    Event as BaseEvent,  # noqa: TC002
)
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.message import event_preprocessor
from nonebot_plugin_orm import get_session
from openai import APIError
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.data_models.telegram_private_access import (
    TelegramPrivateAccess,
)
from src.plugins.yawn_core.llm import background_priority
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.private_chat_bridge import private_turn_lock
from src.plugins.yawn_core.telegram_private_access import (
    telegram_private_access_enabled,
)
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.private.proactive.candidates import (
    Candidate,
    collect_candidates,
    filter_candidates,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.decision import (
    OfferResult,
    decide,
    notice_payload,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.feedback import (
    close_from_activity,
    record_attempt,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.gates import (
    Facts,
    agent_on,
    clock_from,
    env_on,
    evaluate_gate,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.policy import (
    OfferSettings,
    load_settings,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.turns import (
    OPENING_NOTES,
    opening_notice,
)
from src.yawn_telegram_adapter import Adapter

from .agent_identity import (
    TelegramPrivateAgentIdentity,
    resolve_telegram_private_command_actor,
)
from .delivery import send_telegram_text
from .history import TelegramTextHistoryKey
from .pilot_bootstrap import (
    _complete,
    _settings,
    telegram_private_profile_root,
)
from .profile import (
    telegram_offer_snapshot,
    update_telegram_reminder_record,
)
from .reminders import reminder_root
from .text_turn import _messages

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime
    from pathlib import Path

    from .pilot_gate import TelegramPrivatePilotEnrollment
    from .text_turn import TelegramCompletion

_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT_OFFERS"
_ARRIVALS: OrderedDict[tuple[str, str], tuple[datetime, int]] = OrderedDict()
_MAX_ARRIVALS = 64


def _enabled() -> bool:
    return (
        os.environ.get(_FLAG) == "1"
        and telegram_private_access_enabled()
        and env_on()
        and agent_on()
    )


@event_preprocessor
async def observe_telegram_private_activity(bot: BaseBot, event: BaseEvent) -> None:
    if not (
        isinstance(bot, Bot)
        and isinstance(bot.adapter, Adapter)
        and isinstance(event, PrivateMessageEvent)
        and event.from_ is not None
        and not event.from_.is_bot
        and event.from_.id == event.chat.id
        and _enabled()
    ):
        return
    pair = bot.self_id, str(event.chat.id)
    if pair not in _settings(os.environ).allowed_bot_users:
        return
    at = now_beijing()
    mark = (at, event.message_id)
    _ARRIVALS[pair] = mark
    _ARRIVALS.move_to_end(pair)
    if len(_ARRIVALS) > _MAX_ARRIVALS:
        _ARRIVALS.popitem(last=False)


async def _allowed(
    bot: Bot,
    entry: TelegramPrivatePilotEnrollment,
    scope: TelegramTextHistoryKey,
    root: Path,
    profile_root: Path | None,
) -> bool:
    settings = _settings(os.environ)
    if not (
        _enabled()
        and settings.active
        and settings.outbound_enabled
        and entry in (settings.enrollment or ())
        and reminder_root(os.environ) == root
        and telegram_private_profile_root(os.environ) == profile_root
        and get_bots().get(entry.bot_id) is bot
        and load_settings().enabled
    ):
        return False
    try:
        async with get_session() as session:
            row = await session.get(
                TelegramPrivateAccess, (scope.bot_id, int(entry.user_id))
            )
            if row is None or not row.active:
                return False
            actor = await resolve_telegram_private_command_actor(
                CommandActor(scope.actor.user, scope.actor.user), session
            )
            return actor == scope.actor
    except SQLAlchemyError:
        return False


async def _draft(
    scope: TelegramTextHistoryKey,
    payload: dict[str, Any],
    now: datetime,
    current: Callable[[], Awaitable[bool]],
    *,
    complete: TelegramCompletion,
) -> OfferResult:
    try:
        notice = opening_notice("offer", payload, user_id=None)
        messages = await _messages(
            scope,
            notice,
            (),
            None,
            now=now,
            sticker_instruction="",
            round_note=OPENING_NOTES["offer"],
        )
        if not await current():
            return OfferResult("user_spoke")
        with background_priority():
            answer = await asyncio.wait_for(
                complete(messages, [], tool_choice="none"), timeout=20
            )
        if not await current():
            return OfferResult("user_spoke")
        if answer is None or answer.tool_calls:
            return OfferResult("failed")
        return decide(answer.content, payload)
    except (APIError, asyncio.TimeoutError, OSError):
        return OfferResult("failed")


def _select_reminders(
    data: dict[str, Any],
    user_id: int,
    settings: OfferSettings,
    facts: Facts,
    at: datetime,
) -> list[Candidate]:
    """当前授权仅覆盖这个 Telegram 身份下的原生提醒。"""
    if not evaluate_gate(data, settings, facts, at, user_id).ok:
        return []
    found = collect_candidates({"reminders": data["reminders"]}, at)
    return filter_candidates(data, found, settings, at)[0]


async def offer_telegram_once(
    root: Path,
    bot: Bot,
    scope: TelegramTextHistoryKey,
    now: datetime,
    *,
    load_arrival: Callable[[], tuple[datetime, int] | None],
    allowed: Callable[[], Awaitable[bool]],
    settings: OfferSettings,
    complete: TelegramCompletion = _complete,
    profile_root: Path | None = None,
) -> OfferResult | None:
    clock = clock_from(now)
    arrival = load_arrival()
    if (
        arrival is None
        or bot.self_id != str(scope.bot_id)
        or private_turn_lock(scope).busy()
        or not await allowed()
    ):
        return None
    facts = Facts(last_user_at=arrival[0], friend=True)
    snapshot = partial(telegram_offer_snapshot, root, profile_root, scope)
    record = await asyncio.to_thread(snapshot)
    if record is None:
        return None
    observe = partial(
        close_from_activity,
        last_user_at=arrival[0],
        now=clock(),
        settings=settings,
    )
    if observe(record):
        update_telegram_reminder_record(root, scope, observe, existing=True)

    plan = partial(
        _select_reminders,
        user_id=scope.actor.storage_user_id,
        settings=settings,
        facts=facts,
    )
    candidates = plan(record, at=clock())
    if not candidates:
        return None

    async def current() -> bool:
        if load_arrival() != arrival or not await allowed():
            return False
        fresh = await asyncio.to_thread(snapshot)
        return (
            fresh is not None
            and not private_turn_lock(scope).busy()
            and load_arrival() == arrival
            and _enabled()
            and load_settings() == settings
            and plan(fresh, at=clock()) == candidates
        )

    result = await _draft(
        scope,
        notice_payload(candidates, settings, facts, now, record),
        now,
        current,
        complete=complete,
    )
    # 慢速生成不挡住真人，最后复核、发送和写回与同会话的日历通知互斥。
    async with private_turn_lock(("telegram_proactive", scope)):
        if result.status == "ready":
            status = await send_telegram_text(bot, scope, result.text, current)
            result = result.after_send(status)
        if result.status in {"user_spoke", "cancelled"}:
            return result
        update_telegram_reminder_record(
            root,
            scope,
            lambda data: record_attempt(
                data,
                result.status,
                clock(),
                candidates=candidates,
                picks=result.picks,
                text=result.text,
                settings=settings,
            ),
            existing=True,
        )
    return result


async def run_configured_telegram_offers(now: datetime) -> int:
    """Use the original scheduler, without QQ account records or a new job."""
    if not _enabled():
        return 0
    root = reminder_root(os.environ)
    profile_root = telegram_private_profile_root(os.environ)
    settings = _settings(os.environ)
    policy = load_settings()
    if (
        root is None
        or not settings.active
        or not settings.outbound_enabled
        or not policy.enabled
    ):
        return 0
    clock = clock_from(now)
    sent = attempted = 0
    bots = get_bots()
    for entry in sorted(
        settings.enrollment or (), key=lambda row: (row.bot_id, row.user_id)
    ):
        pair = entry.bot_id, entry.user_id
        bot = bots.get(entry.bot_id)
        if (
            pair not in _ARRIVALS
            or not isinstance(bot, Bot)
            or not isinstance(bot.adapter, Adapter)
        ):
            continue
        identity = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, entry.user_id)
        scope = TelegramTextHistoryKey(
            int(entry.bot_id),
            TelegramPrivateAgentIdentity(identity, entry.storage_user_id),
        )
        try:
            result = await offer_telegram_once(
                root,
                bot,
                scope,
                clock(),
                load_arrival=partial(_ARRIVALS.get, pair),
                allowed=partial(_allowed, bot, entry, scope, root, profile_root),
                settings=policy,
                complete=_complete,
                profile_root=profile_root,
            )
        except (OSError, ValueError):
            continue
        if result is not None:
            attempted += 1
            sent += result.status == "sent"
        if attempted >= policy.per_tick:
            break
    return sent
