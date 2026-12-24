"""Native Telegram port for the existing active group participation decision."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from nonebot import logger
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.llm import resolve_llm_request
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.yawn_agent.context.models import (
    build_current_turn,
    now_beijing,
)
from src.plugins.yawn_core.yawn_agent.group import proactive
from src.plugins.yawn_core.yawn_agent.group.conversation import (
    begin_followup_evaluation,
    close_conversation,
    conversation_is_current,
    finish_followup_evaluation,
    mark_bot_reply,
    observe_member_message,
)
from src.plugins.yawn_core.yawn_agent.group.participation import pause
from src.plugins.yawn_core.yawn_agent.group.participation.turn import (
    Admission,
    Candidate,
    context_version,
)
from src.plugins.yawn_core.yawn_agent.group.participation.window import (
    has_later_update,
    recent_window,
)
from src.plugins.yawn_core.yawn_agent.group.proactive_policy import (
    apply_persona_behavior_to_decision,
    build_user_prompt_parts,
    day_count,
    decide_proactive_reply,
)
from src.plugins.yawn_core.yawn_agent.prompts.group import build_messages, clock_payload
from src.plugins.yawn_core.yawn_agent.prompts.persona import (
    effective_persona_card,
    persona_behavior,
    resolve_persona,
)
from src.plugins.yawn_core.yawn_agent.runtime.progress_notice import strip_rhythm_markup
from src.plugins.yawn_core.yawn_agent.speech.emotion import (
    emotion_context_state,
    update_emotion_state,
)
from src.plugins.yawn_core.yawn_agent.speech.receipt import SendResult
from src.plugins.yawn_core.yawn_agent.speech.rhythm import declared_emotion
from src.yawn_telegram_adapter import Adapter

from .capture import group_agent_admission
from .context import telegram_group_text_context

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent

    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.group.conversation import ConversationBatch
    from src.plugins.yawn_core.yawn_agent.group.participation.window import Window
    from src.plugins.yawn_core.yawn_agent.group.proactive_policy import (
        ProactiveDecision,
    )

FOLLOWUP_FLAG = "TELEGRAM_GROUP_AGENT_SHORT_CONVERSATION"
INTERJECTION_FLAG = "TELEGRAM_GROUP_AGENT_ACTIVE_INTERJECTION"
DAILY_CAP = 3
MIN_GAP = timedelta(minutes=10)
_MAX_TEXT = 4000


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


def _active_enabled(
    bot: Bot, event: GroupMessageEvent, config: GroupAgentConfig
) -> bool:
    adapter = bot.adapter
    return (
        os.getenv(INTERJECTION_FLAG) == "1"
        and config.proactive_enabled
        and config.proactive_active_enabled
        and config.proactive_active_probability > 0
        and isinstance(adapter, Adapter)
        and adapter.allows_group_context(bot, event.chat.id)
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
    pause.interrupt(group)
    directed = (
        explicit
        or event.reply_to_message is not None
        or any(
            part.type in {"mention", "text_mention"} for part in event.original_message
        )
    )
    if _short_enabled(bot, event, config):

        async def followup(batch: ConversationBatch) -> None:
            await _participate(
                bot,
                event,
                incoming,
                admission,
                Candidate(group, canonical_bot, batch=batch),
            )

        if observe_member_message(
            canonical_bot,
            group,
            user_id=user,
            message_id=event.message_id,
            explicit_trigger=directed,
            followup_handler=followup,
        ):
            return
    else:
        close_conversation(canonical_bot, group, reason="Telegram 短会话已关闭")
    if directed or not _active_enabled(bot, event, config):
        return
    arrival = now_beijing()

    async def read() -> Window | None:
        async with get_session() as session:
            verified = await group_agent_admission(
                session, incoming, bot_id=int(bot.self_id)
            )
            if (
                not verified
                or verified[:3] != admission[:3]
                or not _active_enabled(bot, event, verified[3])
            ):
                return None
            return await recent_window(
                session,
                verified[3],
                canonical_bot,
                now_beijing(),
                telegram_turn=(arrival, user, event.message_id),
            )

    async def participate(window: Window) -> None:
        await _participate(
            bot,
            event,
            incoming,
            admission,
            Candidate(group, canonical_bot, window=window),
        )

    pause.schedule(group, read, participate)


async def _native_prompt(
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    config: GroupAgentConfig,
    candidate: Candidate,
) -> list[Any] | None:
    window = candidate.window
    actor = candidate.actor
    if actor is None or (window and not pause.try_probe(candidate.group_id)):
        return None
    current = build_current_turn(
        message_id=event.message_id,
        user_id=actor,
        name=event.from_.first_name,
        role="member",
        title=None,
        content=incoming.text,
        trigger=candidate.scene,
        received_at=window.at if window else now_beijing(),
    )
    async with get_session() as session:
        context = await telegram_group_text_context(
            session,
            candidate.group_id,
            candidate.bot_id,
            current,
            model=resolve_llm_request("agent_proactive").model,
            bot=bot if not incoming.forwarded else None,
            native_chat_id=event.chat.id,
        )
    if not context.get("messages"):
        return None
    context["messages"].append(current.as_dict())
    context["clock"] = clock_payload(now_beijing())
    context["emotion_state"] = emotion_context_state(
        config.emotion_state,
        actor=candidate.actor,
        now=now_beijing(),
        expressiveness=effective_persona_card(config).expressiveness,
    )
    prompt, _ = build_messages(
        persona=resolve_persona(config),
        tools=[],
        context=context,
        user_prompt="",
        speech_source=candidate.scene,
        user_prompt_parts=build_user_prompt_parts(
            candidate.scene,
            config,
            turn=candidate.turn,
            pace=window.pace if window else None,
            telegram=True,
        ),
    )
    return prompt


async def _send_participation(
    bot: Bot,
    chat_id: int,
    decision: ProactiveDecision,
    config: GroupAgentConfig,
    allowed: Callable[[], Awaitable[bool]],
) -> SendResult | None:
    adapter = bot.adapter
    body = strip_rhythm_markup(decision.text).strip()[:_MAX_TEXT]
    if (
        not isinstance(adapter, Adapter)
        or not decision.should_speak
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


async def _admit_native(
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    candidate: Candidate,
    version: tuple[Any, ...],
) -> Admission | None:
    """身份、原生授权和消息先后按 Telegram 校验，群聊节奏由两端共用。"""
    gid, bid = candidate.group_id, candidate.bot_id
    async with get_session() as session:
        verified = await group_agent_admission(
            session, incoming, bot_id=int(bot.self_id)
        )
        if verified is None or verified[:3] != (candidate.actor, gid, bid):
            return None
        config = verified[3]
        now = now_beijing()
        if (
            version != context_version(config)
            or day_count(config, now) >= min(config.daily_limit, DAILY_CAP)
            or await has_later_update(session, gid, bid, event.message_id)
        ):
            return None
        if batch := candidate.batch:
            if not _short_enabled(bot, event, config) or not conversation_is_current(
                batch
            ):
                return None
            return Admission(config, event.message_id, {"session_id": batch.session_id})
        if not _active_enabled(bot, event, config) or (
            config.last_proactive_at is not None
            and now - config.last_proactive_at < MIN_GAP
        ):
            return None
        return await proactive.admit_opening(
            session, config, candidate, now, event.message_id
        )


async def _record(
    admission: Admission,
    candidate: Candidate,
    result: SendResult | None,
    decision: ProactiveDecision,
    *,
    failed: bool,
) -> None:
    extra = {"platform": "telegram", **admission.facts}
    action = "close"
    async with get_session() as session:
        stored = await session.get(type(admission.config), candidate.group_id)
        if stored is None:
            return
        now = now_beijing()
        if result is not None:
            if result.sent and (emotion := declared_emotion(decision.text)):
                stored.emotion_state = update_emotion_state(
                    stored.emotion_state, emotion, now=now, actor=candidate.actor
                )
            await proactive._apply_result(
                session,
                stored,
                now=now,
                send_result=result,
                history_text=result.normalized_text,
                day_count=day_count(stored, now),
                bot_id=candidate.bot_id,
                scene=candidate.scene,
                reason=decision.reason,
                session_turn=candidate.turn,
                extra=extra,
                topic=decision.topic,
            )
        else:
            action, reason = decision.action, decision.reason
            if failed:
                action, reason = "error", proactive._llm_failure_reason()[0]
            elif decision.should_speak:
                action, reason = "wait", "无可发送的新文本"
            proactive._add_participation_audit(
                session,
                candidate.group_id,
                scene=candidate.scene,
                action=action,
                session_turn=candidate.turn,
                reason=reason,
                **extra,
            )
        await session.commit()
    if candidate.batch:
        finish_followup_evaluation(candidate.batch, action)


async def _participate(
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    admission: tuple[int, int, int, GroupAgentConfig],
    candidate: Candidate,
) -> None:
    _, group, canonical_bot, initial = admission
    batch = candidate.batch
    version = context_version(initial)
    lock = proactive.group_lock(group, canonical_bot)

    async def fresh() -> Admission | None:
        current = await _admit_native(bot, event, incoming, candidate, version)
        return current if not changed.is_set() else None

    async def allowed() -> bool:
        return await fresh() is not None

    try:
        with pause.watch(group) as changed:
            async with proactive.background_slots:
                async with lock:
                    current = await fresh()
                    if current is None or (
                        batch and not begin_followup_evaluation(batch)
                    ):
                        return
                    prompt = await _native_prompt(
                        bot, event, incoming, current.config, candidate
                    )
                if not prompt or not await allowed():
                    return
                raw = await proactive._generate_proactive_reply(prompt, group_id=group)
            async with lock:
                current = await fresh()
                if current is None:
                    return
                decision = apply_persona_behavior_to_decision(
                    current.config, decide_proactive_reply(raw or "")
                )
                result = await _send_participation(
                    bot, event.chat.id, decision, current.config, allowed
                )
                if result is None and not await allowed():
                    return
                await _record(current, candidate, result, decision, failed=not raw)
                if batch is None and result is not None:
                    start_native_short_conversation(
                        bot, event, group, canonical_bot, current.config
                    )
    except TelegramOutboundAuthorizationError:
        return
    except (TelegramAdapterException, SQLAlchemyError):
        logger.warning("Telegram 群主动插话未完成。")
