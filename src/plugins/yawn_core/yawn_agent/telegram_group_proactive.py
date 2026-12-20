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
from .conversation import (
    begin_followup_evaluation,
    close_conversation,
    conversation_is_current,
    finish_followup_evaluation,
    mark_bot_reply,
    observe_member_message,
)
from .outbound import SendResult
from .persona import persona_behavior, resolve_persona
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
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .conversation import ConversationBatch

FOLLOWUP_FLAG = "TELEGRAM_GROUP_AGENT_SHORT_CONVERSATION"
INTERJECTION_FLAG = "TELEGRAM_GROUP_AGENT_ACTIVE_INTERJECTION"
_PROBE_SECONDS = 60
_MAX_PROBED_ROOMS = 64
DAILY_CAP = 3
MIN_GAP = timedelta(minutes=10)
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
    return _day_count(config, now) < min(config.daily_limit, DAILY_CAP) and (
        config.last_proactive_at is None or now - config.last_proactive_at >= MIN_GAP
    )


def _short_enabled(
    bot: Bot, event: GroupMessageEvent, config: GroupAgentConfig
) -> bool:
    adapter = bot.adapter
    return (
        os.getenv(FOLLOWUP_FLAG) == "1"
        and config.proactive_enabled
        and config.short_conversation_enabled
        and isinstance(adapter, Adapter)
        and adapter.allows_group_context(bot, event.chat.id)
    )


def followup_limit(config: GroupAgentConfig | None) -> int:
    return min(2, persona_behavior(config).max_followup_bot_turns)


def start_native_short_conversation(
    bot: Bot,
    event: GroupMessageEvent,
    group: int,
    canonical_bot: int,
    config: GroupAgentConfig,
) -> None:
    cap = followup_limit(config)
    if cap > 1 and _short_enabled(bot, event, config):
        mark_bot_reply(
            canonical_bot, group, topic=None, source="telegram", max_bot_turns=cap
        )


async def route_native_group_participation(
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    admission: tuple[int, int, int, GroupAgentConfig],
    *,
    explicit: bool,
) -> None:
    user, group, canonical_bot, config = admission
    if _short_enabled(bot, event, config):

        async def followup(batch: ConversationBatch) -> None:
            await consider_active_interjection(
                bot, event, incoming, admission, batch=batch
            )

        if observe_member_message(
            canonical_bot,
            group,
            user_id=user,
            message_id=event.message_id,
            explicit_trigger=explicit,
            followup_handler=followup,
        ):
            return
    else:
        close_conversation(canonical_bot, group, reason="Telegram 短会话已关闭")
    if not explicit:
        await consider_active_interjection(bot, event, incoming, admission)


async def _active_window(
    session: AsyncSession,
    config: GroupAgentConfig,
    *,
    bot_id: int,
    message_id: int,
    now: datetime,
) -> bool:
    group = config.group_id
    repo = AgentContextRepository(session)
    metadata = await repo.load_scope_metadata(group)
    counts = await repo.load_activity_window(
        group,
        now,
        bot_id=bot_id,
        exclude_user_ids=metadata.opted_out_user_ids,
        retention_at=now,
        telegram_before_id=message_id,
    )
    snapshot = ActivitySnapshot(
        **counts,
        proactive_today=_day_count(config, now),
        last_proactive_at=config.last_proactive_at,
        last_agent_at=config.last_agent_at,
    )
    return should_proactively_speak(config, snapshot, now) == "active"


async def _send_participation(
    bot: Bot,
    chat_id: int,
    body: str,
    config: GroupAgentConfig,
    allowed: Callable[[], Awaitable[bool]],
) -> SendResult | None:
    adapter = bot.adapter
    if (
        not isinstance(adapter, Adapter)
        or not body
        or proactive._near_duplicate_of(body, proactive._recent_reply_texts(config))
        is not None
    ):
        return None
    receipt = await adapter.send_guarded_group_agent_text(
        bot,
        chat_id=chat_id,
        text=body,
        before_attempt=allowed,
    )
    if receipt is None:
        return None
    return SendResult(
        sent=True, message_id=receipt, normalized_text=body, segment_types=("text",)
    )


async def consider_active_interjection(  # noqa: C901, PLR0911 - independent native gates
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    admission: tuple[int, int, int, GroupAgentConfig],
    *,
    batch: ConversationBatch | None = None,
) -> None:
    user, group, canonical_bot, config = admission
    adapter = bot.adapter

    def enabled() -> bool:
        if batch is not None:
            return conversation_is_current(batch) and _short_enabled(
                bot, event, admission[3]
            )
        return (
            os.environ.get(INTERJECTION_FLAG) == "1"
            and isinstance(adapter, Adapter)
            and adapter.allows_group_context(bot, event.chat.id)
        )

    if (
        not isinstance(adapter, Adapter)
        or not enabled()
        or not config.proactive_enabled
        or (
            batch is None
            and (
                not config.proactive_active_enabled
                or _throttled((group, canonical_bot))
            )
        )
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
                if (
                    _short_enabled(bot, event, active)
                    if batch is not None
                    else active.proactive_enabled and active.proactive_active_enabled
                )
                else None
            )

    async def allowed() -> bool:
        return await fresh_config() is not None

    scene = "followup" if batch is not None else "active"
    turn = batch.bot_turns + 1 if batch is not None else 1
    async with proactive.group_lock(group, canonical_bot):
        try:
            if await fresh_config() is None or (
                batch is not None and not begin_followup_evaluation(batch)
            ):
                return
            now = now_beijing()
            async with get_session() as session:
                config = await session.get(type(config), group)
                if config is None or not (
                    _native_limit(config, now)
                    if batch is None
                    else _day_count(config, now) < min(config.daily_limit, DAILY_CAP)
                ):
                    return
                if batch is None and not await _active_window(
                    session,
                    config,
                    bot_id=canonical_bot,
                    message_id=event.message_id,
                    now=now,
                ):
                    return
                current = build_current_turn(
                    message_id=event.message_id,
                    user_id=user,
                    name=event.from_.first_name,
                    role="member",
                    title=None,
                    content=incoming.text,
                    trigger=scene,
                    received_at=now,
                )
                context = await telegram_group_text_context(
                    session,
                    group,
                    canonical_bot,
                    current,
                    model=resolve_llm_request("agent_proactive").model,
                    bot=bot if not incoming.forwarded else None,
                    native_chat_id=event.chat.id,
                )
            if not context.get("messages") or not await allowed():
                return
            context["messages"].append(current.as_dict())
            prompt, _ = build_messages(
                persona=resolve_persona(config),
                tools=[],
                context=context,
                user_prompt="",
                user_prompt_parts=build_user_prompt_parts(scene, config, turn=turn),
            )
            raw = await proactive._generate_proactive_reply(prompt, group_id=group)
            if not await allowed():
                return
            decision = apply_persona_behavior_to_decision(
                config, decide_proactive_reply(raw or "")
            )
            body = strip_rhythm_markup(decision.text).strip()[:_MAX_TEXT]
            result = (
                await _send_participation(
                    bot,
                    event.chat.id,
                    body,
                    config,
                    allowed,
                )
                if decision.should_speak
                else None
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
                    scene=scene,
                    reason=decision.reason,
                    session_turn=turn,
                    extra={"platform": "telegram"},
                )
                await session.commit()
            if batch is not None:
                finish_followup_evaluation(
                    batch, "stop" if decision.should_speak else decision.action
                )
            elif result is not None:
                start_native_short_conversation(
                    bot, event, group, canonical_bot, config
                )
        except TelegramOutboundAuthorizationError:
            return
        except (TelegramAdapterException, SQLAlchemyError):
            logger.warning("Telegram 群主动插话未完成。")
