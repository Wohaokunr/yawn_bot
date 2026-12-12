"""Telegram transport for the original private offer tick and policy."""

from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from nonebot import get_bots
from nonebot.adapters import (
    Bot as BaseBot,  # noqa: TC002 - NoneBot inspects annotations
)
from nonebot.adapters import (
    Event as BaseEvent,  # noqa: TC002 - NoneBot inspects annotations
)
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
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
from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.telegram_private_access import (
    telegram_private_access_enabled,
)
from src.yawn_telegram_adapter import Adapter

from . import private_offers as po
from . import private_turn_taking as turn_taking
from .context import now_beijing
from .private_offer_policy import OfferSettings, load_settings
from .private_offer_turn import OfferResult, agent_on, build_offer_notice, env_on
from .private_organizer import in_quiet_hours
from .private_prompt import PRIVATE_OFFER_TURN
from .telegram_private_agent_identity import (
    TelegramPrivateAgentIdentity,
    resolve_telegram_private_command_actor,
)
from .telegram_private_history import TelegramTextHistoryKey
from .telegram_private_pilot_bootstrap import (
    _complete,
    _settings,
    telegram_private_profile_root,
)
from .telegram_private_profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    telegram_private_delivery_preferences,
    update_telegram_reminder_record,
)
from .telegram_private_reminders import reminder_root
from .telegram_private_text_turn import _messages

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime
    from pathlib import Path

    from .telegram_private_pilot_gate import TelegramPrivatePilotEnrollment
    from .telegram_private_text_turn import TelegramCompletion

_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT_OFFERS"
_ARRIVALS: OrderedDict[tuple[str, str], tuple[datetime, int]] = OrderedDict()
_MAX_ARRIVALS = 64
_MAX_TEXT = 4096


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


async def _propose(  # noqa: PLR0911, PLR0913 - explicit outcomes and native sender ports
    bot: Bot,
    scope: TelegramTextHistoryKey,
    payload: dict[str, Any],
    now: datetime,
    current: Callable[[], Awaitable[bool]],
    *,
    complete: TelegramCompletion,
) -> OfferResult:
    try:
        notice = build_offer_notice(payload)
        messages = await _messages(
            scope,
            notice,
            (),
            None,
            now=now,
            sticker_instruction="",
            round_note=("private.offer_turn", PRIVATE_OFFER_TURN),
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
        silence = turn_taking.parse_silence(answer.content or "")
        text, picks, skip = po.parse_pick(silence.text, len(payload["things"]))
        if (skip or silence.silent) and payload["may_skip"]:
            return OfferResult("skipped")
        if not text or len(text) > _MAX_TEXT:
            return OfferResult("failed")
        receipt = await TelegramTextOutbound(bot).send_guarded_private_text(
            OutboundText(scope.actor.user, text), before_attempt=current
        )
        if receipt.isascii() and receipt.isdecimal() and not receipt.startswith("0"):
            return OfferResult("sent", text, picks[: payload["ask_at_most"]])
    except TelegramOutboundAuthorizationError:
        return OfferResult("user_spoke")
    except (TelegramAdapterException, APIError, asyncio.TimeoutError, OSError):
        pass
    return OfferResult("failed")


async def offer_telegram_once(  # noqa: PLR0913 - scoped native adapter ports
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
    started = time.monotonic()
    arrival = load_arrival()
    if arrival is None or bot.self_id != str(scope.bot_id) or not await allowed():
        return None
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.REMINDERS)
    if record is None or not isinstance(record.get("reminders"), list):
        return None
    def delivery_allowed(at: datetime) -> bool:
        prefs = telegram_private_delivery_preferences(profile_root, scope)
        return prefs.get("proactive") is not False and not in_quiet_hours(prefs, at)

    if not await asyncio.to_thread(delivery_allowed, now):
        return None
    facts = po.Facts(last_user_at=arrival[0], friend=True)
    if not po.evaluate_gate(
        record, settings, facts, now, scope.actor.storage_user_id
    ).ok:
        return None
    candidates, _ = po.filter_candidates(
        record,
        po.collect_candidates({"reminders": record["reminders"]}, now),
        settings,
        now,
    )
    if not candidates:
        return None

    async def current() -> bool:
        at = now + timedelta(seconds=time.monotonic() - started)
        return (
            load_arrival() == arrival
            and await allowed()
            and await asyncio.to_thread(delivery_allowed, at)
            and load_arrival() == arrival
        )

    result = await _propose(
        bot,
        scope,
        po.notice_payload(candidates, settings, facts, now, record),
        now,
        current,
        complete=complete,
    )
    if result.status != "user_spoke":
        update_telegram_reminder_record(
            root,
            scope,
            lambda data: po.record_attempt(
                data,
                result.status,
                now,
                candidates=candidates,
                picks=result.picks,
                text=result.text,
                settings=settings,
            ),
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
    if root is None or not settings.active or not policy.enabled:
        return 0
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
                now,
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
