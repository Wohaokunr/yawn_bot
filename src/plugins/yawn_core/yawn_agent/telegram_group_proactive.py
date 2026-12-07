"""Native Telegram port for the existing active group participation decision."""

from __future__ import annotations

import os
import time
from collections import OrderedDict
from datetime import timedelta
from typing import TYPE_CHECKING

from nonebot import logger
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.llm import resolve_llm_request
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.yawn_telegram_adapter import Adapter

from . import proactive
from .context import ActivitySnapshot, build_current_turn, now_beijing
from .context_repository import AgentContextRepository
from .outbound import SendResult
from .persona import resolve_persona
from .proactive_policy import (
    apply_persona_behavior_to_decision,
    build_user_prompt_parts,
    decide_proactive_reply,
    should_proactively_speak,
)
from .progress_notice import strip_rhythm_markup
from .prompt import build_messages
from .telegram_group_capture import group_agent_admission
from .telegram_group_context import telegram_group_text_context

if TYPE_CHECKING:
    from datetime import datetime

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent

    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
    from src.plugins.yawn_core.platform.message import IncomingMessage

_FLAG = "TELEGRAM_GROUP_AGENT_ACTIVE_INTERJECTION"
_PROBE_SECONDS = 60
_MAX_PROBED_ROOMS = 64
_DAILY_CAP = 3
_MIN_GAP = timedelta(minutes=10)
_MAX_TEXT = 4000
_probes: OrderedDict[tuple[int, int], float] = OrderedDict()


def _throttled(scope: tuple[int, int]) -> bool:
    instant = time.monotonic()
    last = _probes.get(scope)
    if last is not None and instant - last < _PROBE_SECONDS:
        return True
    _probes[scope] = instant
    _probes.move_to_end(scope)
    if len(_probes) > _MAX_PROBED_ROOMS:
        _probes.popitem(last=False)
    return False


def _day_count(config: GroupAgentConfig, now: datetime) -> int:
    return (
        int(config.proactive_count or 0)
        if config.proactive_day == now.date().isoformat()
        else 0
    )


def _native_limit(config: GroupAgentConfig, now: datetime) -> bool:
    return _day_count(config, now) < min(config.daily_limit, _DAILY_CAP) and (
        config.last_proactive_at is None or now - config.last_proactive_at >= _MIN_GAP
    )


async def consider_active_interjection(  # noqa: C901, PLR0911 - independent native gates
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    admission: tuple[int, int, int, GroupAgentConfig],
) -> None:
    user, group, canonical_bot, config = admission
    adapter = bot.adapter

    def enabled() -> bool:
        return (
            os.environ.get(_FLAG) == "1"
            and isinstance(adapter, Adapter)
            and adapter.allows_group_context(bot, event.chat.id)
        )

    if (
        not isinstance(adapter, Adapter)
        or not enabled()
        or not config.proactive_enabled
        or not config.proactive_active_enabled
        or _throttled((group, canonical_bot))
    ):
        return

    async def fresh_config() -> GroupAgentConfig | None:
        if not enabled():
            return None
        async with get_session() as session:
            verified = await group_agent_admission(
                session, incoming, bot_id=int(bot.self_id)
            )
            if verified is None or verified[:3] != admission[:3]:
                return None
            active = verified[3]
            return (
                active
                if active.proactive_enabled and active.proactive_active_enabled
                else None
            )

    async def allowed() -> bool:
        return await fresh_config() is not None

    async with proactive.group_lock(group, canonical_bot):
        try:
            if await fresh_config() is None:
                return
            now = now_beijing()
            async with get_session() as session:
                config = await session.get(type(config), group)
                if config is None or not _native_limit(config, now):
                    return
                repo = AgentContextRepository(session)
                metadata = await repo.load_scope_metadata(group)
                counts = await repo.load_activity_window(
                    group,
                    now,
                    bot_id=canonical_bot,
                    exclude_user_ids=metadata.opted_out_user_ids,
                    retention_at=now,
                    telegram_before_id=event.message_id,
                )
                snapshot = ActivitySnapshot(
                    **counts,
                    proactive_today=_day_count(config, now),
                    last_proactive_at=config.last_proactive_at,
                    last_agent_at=config.last_agent_at,
                )
                if should_proactively_speak(config, snapshot, now) != "active":
                    return
                current = build_current_turn(
                    message_id=event.message_id,
                    user_id=user,
                    name=event.from_.first_name,
                    role="member",
                    title=None,
                    content=incoming.text,
                    trigger="active",
                    received_at=now,
                )
                context = await telegram_group_text_context(
                    session,
                    group,
                    canonical_bot,
                    current,
                    model=resolve_llm_request("agent_proactive").model,
                )
            if not context.get("messages") or not await allowed():
                return
            context["messages"].append(current.as_dict())
            prompt, _ = build_messages(
                persona=resolve_persona(config),
                tools=[],
                context=context,
                user_prompt="",
                user_prompt_parts=build_user_prompt_parts("active", config, turn=1),
            )
            raw = await proactive._generate_proactive_reply(prompt)
            if not await allowed():
                return
            decision = apply_persona_behavior_to_decision(
                config, decide_proactive_reply(raw or "")
            )
            body = strip_rhythm_markup(decision.text).strip()[:_MAX_TEXT]
            result: SendResult | None = None
            if (
                decision.should_speak
                and body
                and proactive._near_duplicate_of(
                    body, proactive._recent_reply_texts(config)
                )
                is None
            ):
                receipt = await adapter.send_guarded_group_agent_text(
                    bot, chat_id=event.chat.id, text=body, before_attempt=allowed
                )
                if receipt is not None:
                    result = SendResult(
                        sent=True,
                        message_id=receipt,
                        normalized_text=body,
                        segment_types=("text",),
                    )
            async with get_session() as session:
                stored = await session.get(type(config), group)
                if stored is None:
                    return
                recorded_at = now_beijing()
                await proactive._apply_result(
                    session,
                    stored,
                    now=recorded_at,
                    send_result=result,
                    history_text=body if result is not None else None,
                    day_count=_day_count(stored, recorded_at),
                    bot_id=canonical_bot,
                    scene="active",
                    reason=decision.reason,
                    session_turn=1,
                    extra={"platform": "telegram"},
                )
                await session.commit()
        except TelegramOutboundAuthorizationError:
            return
        except (TelegramAdapterException, SQLAlchemyError):
            logger.warning("Telegram 群主动插话未完成。")
