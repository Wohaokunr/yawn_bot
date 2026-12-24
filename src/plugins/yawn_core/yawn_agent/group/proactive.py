# ruff: noqa: TID252,PLR0913
"""群聊主动参与。新消息触发插话或续聊，分钟任务仅找冷场，三个场景共用一次回合。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from nonebot import get_driver, logger
from nonebot_plugin_apscheduler import scheduler
from nonebot_plugin_orm import get_session
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ...data_models.agent_audit import AgentAudit
from ...data_models.group_agent_config import GroupAgentConfig
from ...data_models.group_agent_message import GroupAgentMessage
from ...llm import (
    NO_OUTPUT_LIMIT,
    ai_config,
    complete,
    decide,
    decision_request,
    last_completion_outcome,
    resolve_llm_request,
)
from ...platform.qq_bots import get_qq_bots as get_bots
from ..adapters.qq.delivery import deliver_prepared, discard_prepared
from ..adapters.qq.outbound import (
    PreparedOutboundMessage,
    PreparedSpeechParts,
    prepare_speech_parts,
    prepare_speech_plan,
    send_prepared_outbound,
)
from ..adapters.telegram.group.retention import is_telegram_raw_only_group
from ..context.loader import load_context as _load_context
from ..context.models import now_beijing
from ..memory.jobs import MEMORY_TRIGGER_COUNT as _MEMORY_TRIGGER_COUNT
from ..memory.jobs import compact_tick as _compact_tick
from ..memory.jobs import memory_due as _memory_due
from ..prompts.group import build_messages, clock_payload
from ..prompts.persona import persona_behavior, resolve_persona
from ..runtime.config_store import agent_runtime_enabled
from ..runtime.execution_trace import (
    begin_execution_trace,
    bind_execution_trace,
    finish_execution_trace,
    reset_execution_trace,
    trace_event,
)
from ..runtime.log import dbg, dbg_exc
from ..speech.delivery import DeliveryOutcome, persist_delivered, queued_trigger_check
from ..speech.emotion import update_emotion_state
from ..speech.finalize import apply_speech_topic
from ..speech.plan import SpeechPlan, speech_plan_from_segments, speech_plan_from_text
from ..speech.runtime import build_runtime_speech_plan, trace_speech_decision
from .activity import latest_activity
from .activity import warmup_state as _warmup_state
from .collector import group_lock, queue_size
from .conversation import (
    ConversationBatch,
    begin_followup_evaluation,
    conversation_is_current,
    current_conversation,
    finish_followup_evaluation,
    mark_bot_reply,
    prune_expired_conversations,
    set_followup_handler,
    shutdown_conversations,
)
from .dialogue_support import persist_bot_reply
from .idle_warmup import WarmupState, effective_idle_threshold_minutes
from .idle_warmup import near_duplicate_of as _near_duplicate_of
from .participation import pause
from .participation.turn import Admission, Candidate, Draft
from .participation.window import Window, latest_message, recent_window
from .proactive_policy import (
    ProactiveDecision as _ProactiveDecision,
)
from .proactive_policy import (
    active_retry_minutes,
    activity_snapshot,
    day_count,
    evaluate_opportunity,
    participation_questions,
    should_proactively_speak,
    start_block,
)
from .proactive_policy import (
    apply_persona_behavior_to_decision as _apply_persona_behavior_to_decision,
)
from .proactive_policy import (
    build_user_prompt_parts as _build_user_prompt_parts,
)
from .proactive_policy import (
    decide_proactive_reply as _decide_proactive_reply,
)
from .proactive_policy import (
    recent_proactive_lines as _recent_proactive_lines,
)

if TYPE_CHECKING:
    from datetime import datetime

    from ..speech.receipt import SendResult

_PROACTIVE_MIN_MAX_TOKENS = 2048
_PROACTIVE_TIMEOUT_SECONDS = 45.0
background_slots = asyncio.Semaphore(3)
_STARTUP_TASKS: set[asyncio.Task[None]] = set()


async def _generate_proactive_reply(
    messages: list[Any], *, group_id: int | None = None
) -> str | None:
    """用统一预算生成主动首轮或短会话续聊决策。"""

    budget = _PROACTIVE_TIMEOUT_SECONDS
    route = decision_request("agent_proactive")
    if route:
        questions = participation_questions(group_id)
        if not questions:
            return json.dumps({"action": "wait", "reason": "已停用主动决策分段"})
        started = time.monotonic()
        values = await decide(route, messages, questions)
        if not values:
            return None
        action = values["participation"]
        if action != "speak":
            return json.dumps({"action": action, "reason": "Decisions"})
        budget -= time.monotonic() - started
        if budget <= 0:
            return None
    return await complete(  # pyright: ignore[reportArgumentType]
        messages,  # pyright: ignore[reportArgumentType]
        task="agent_proactive",
        max_tokens=NO_OUTPUT_LIMIT,
        timeout=budget,
    )


_LLM_FAILURE_REASONS = {
    "timeout": "LLM 请求超时",
    "not_configured": "LLM 未配置密钥",
    "empty": "LLM 返回空内容",
    "error": "LLM 接口报错",
}


def _llm_failure_reason() -> tuple[str, str]:
    """主动/续聊生成拿到 None 时，给审计写一个可区分的原因与原因码。"""

    code = last_completion_outcome() or "empty"
    return _LLM_FAILURE_REASONS.get(code, "LLM 返回空内容"), code


def _add_participation_audit(
    session: Any,
    group_id: int,
    *,
    scene: str,
    action: str,
    session_turn: int,
    reason: str,
    result: str | None = None,
    detail: str | None = None,
    **extra: Any,
) -> None:
    """主动/续聊每个决策都留一条审计；所有分支共用同一格式。"""

    session.add(
        AgentAudit(
            group_id=group_id,
            actor_user_id=None,
            created_at=now_beijing(),
            tool_name="proactive_reply",
            arguments={
                "scene": scene,
                "action": action,
                "session_turn": session_turn,
                **extra,
                "reason": reason[:240],
            },
            result=result or action,
            detail=(reason if detail is None else detail)[:500],
        )
    )


def schedule_interjection(group_id: int, bot_id: int, message_id: int) -> None:
    """仅由已落库、没有被明确对话或短会话接管的新消息调用。"""

    async def read() -> Window | None:
        async with get_session() as session:
            config = await session.get(GroupAgentConfig, group_id)
            now = now_beijing()
            if (
                config is None
                or not config.proactive_active_enabled
                or not config.proactive_active_probability
                or start_block(config, activity_snapshot(config, now), now)
            ):
                return None
            window = await recent_window(session, config, bot_id, now)
            return window if window and window.message_id == message_id else None

    async def participate(window: Window) -> None:
        await _process_candidate(
            Candidate(group_id, bot_id, window=window), list(get_bots().values())
        )

    pause.schedule(group_id, read, participate)


async def _collect_candidates(session: Any, now: datetime) -> list[Candidate]:
    """分钟任务只扫描冷场。每个群独立失败，不重复处理任何热聊消息。"""
    ids = (
        await session.scalars(
            select(GroupAgentConfig.group_id).where(
                GroupAgentConfig.enabled.is_(True),
                GroupAgentConfig.proactive_enabled.is_(True),
                GroupAgentConfig.proactive_probability > 0,
            )
        )
    ).all()
    candidates: list[Candidate] = []
    for gid in ids:
        try:
            config = await session.get(GroupAgentConfig, gid)
            if (
                config is None
                or await is_telegram_raw_only_group(session, gid)
                or not await agent_runtime_enabled(session, gid, config=config)
                or start_block(config, activity_snapshot(config, now), now)
            ):
                continue
            last = await latest_activity(session, gid, now)
            if (
                last is None
                or (now - last).total_seconds()
                < effective_idle_threshold_minutes(config) * 60
            ):
                continue
            state = await _warmup_state(session, gid, now, last_human_at=last)
            if (
                should_proactively_speak(
                    config, activity_snapshot(config, now, warmup=state), now
                )
                != "warmup"
            ):
                continue
            bot_id = await _latest_group_bot_id(session, gid)
            if bot_id is not None:
                candidates.append(Candidate(gid, bot_id))
        except Exception:  # noqa: BLE001
            await session.rollback()
            logger.exception("群 %s 暖场筛选失败", gid)
    return candidates


async def _apply_result(
    session: Any,
    config: GroupAgentConfig,
    *,
    now: datetime,
    send_result: SendResult | None,
    history_text: str | None,
    day_count: int,
    bot_id: int | None,
    scene: str,
    reason: str,
    session_turn: int,
    target_user_id: int | None = None,
    confidence: float | None = None,
    topic: str | None = None,
    extra: dict[str, Any] | None = None,
    delivery: DeliveryOutcome | None = None,
) -> None:
    """仅已送达或回执不明的消息推进发言记录。分条共用一次额度和一条审计。"""
    if send_result is None or not send_result.ends_turn:
        return
    text = send_result.normalized_text or history_text or "[结构化消息]"
    config.last_proactive_at = now
    config.last_agent_at = now
    config.proactive_day = now.date().isoformat()
    config.proactive_count = day_count + 1
    history = list(config.recent_response_fingerprints or [])
    history.append({"text": text[:500], "at": now.isoformat(), "input": "proactive"})
    config.recent_response_fingerprints = history[-8:]
    details = dict(extra or {})
    if delivery is not None and len(delivery.results) > 1:
        details["parts"] = len(delivery.results)
    _add_participation_audit(
        session,
        config.group_id,
        scene=scene,
        action="speak",
        session_turn=session_turn,
        reason=reason,
        detail=text,
        result="speak" if send_result.sent else "delivery_unknown",
        delivery_state=send_result.delivery_state,
        target_user_id=target_user_id,
        confidence=confidence,
        topic=(topic or "")[:80] or None,
        **details,
    )
    if delivery is not None:
        await persist_delivered(
            delivery,
            persist_bot_reply,
            session,
            int(bot_id or 0),
            int(config.group_id),
            int(config.raw_retention_days),
        )
    elif send_result.sent:
        await persist_bot_reply(
            session,
            int(bot_id or 0),
            int(config.group_id),
            send_result.message_id,
            send_result.normalized_text,
            int(config.raw_retention_days),
            segments=send_result.segments,
            reply_chain=send_result.reply_chain,
            forward_tree=send_result.forward_tree,
            media_refs=send_result.media_refs,
        )


def _recent_reply_texts(config: GroupAgentConfig) -> list[str]:
    return [
        str(item.get("text") or "")
        for item in (config.recent_response_fingerprints or [])
        if isinstance(item, dict) and item.get("text")
    ]


async def _prepare_proactive_message(
    decision: _ProactiveDecision | SpeechPlan,
    *,
    session: Any,
    group_id: int,
    speech_user_text: str = "",
    recent_speech: tuple[str, ...] | list[str] = (),
    emotion_state: object = None,
    split: bool = False,
) -> PreparedOutboundMessage | PreparedSpeechParts:
    """Compatibility parser boundary -> unified SpeechPlan -> outbound.

    ``split=True`` 时按发送节奏规划成多条（主动/续聊的真实发送路径）；
    默认仍返回单条，供只关心消息形状的调用方使用。
    """

    if isinstance(decision, SpeechPlan):
        plan = decision
    elif decision.segments:
        plan = speech_plan_from_segments(
            list(decision.segments),
            scene="conversation",
            target=None,
            reason=decision.reason,
            confidence=decision.confidence,
        )
    else:
        plan = speech_plan_from_text(
            decision.text,
            scene="conversation",
            reason=decision.reason,
            confidence=decision.confidence,
        )
    trace_context = {
        "emotion": emotion_state,
        "participation_action": plan.action,
    }
    if split:
        return await prepare_speech_parts(
            plan,
            session=session,
            group_id=group_id,
            actor_user_id=None,
            speech_user_text=speech_user_text,
            recent_speech=recent_speech,
            speech_autofix=True,
            trace_context=trace_context,
            emotion=emotion_state,
        )
    return await prepare_speech_plan(
        plan,
        session=session,
        group_id=group_id,
        actor_user_id=None,
        speech_user_text=speech_user_text,
        recent_speech=recent_speech,
        speech_autofix=True,
        trace_context=trace_context,
    )


async def _deliver_proactive(
    bot: Any,
    group_id: int,
    prepared: Any,
    *,
    session: Any,
    source: str,
) -> DeliveryOutcome:
    """主动/续聊按节奏分条发送；群里有人排队找 Bot 时剩下的合并立刻发完。"""

    messages = (
        prepared.messages if isinstance(prepared, PreparedSpeechParts) else (prepared,)
    )
    delays = (
        prepared.delays
        if isinstance(prepared, PreparedSpeechParts)
        else tuple(0.0 for _ in messages)
    )

    async def send_one(part: Any, _index: int) -> SendResult:
        return await send_prepared_outbound(
            bot,
            group_id,
            part,
            session=session,
            actor_user_id=None,
            source=source,
        )

    return await deliver_prepared(
        list(messages),
        delays=delays,
        send_one=send_one,
        hurry=queued_trigger_check(
            group_id, int(str(getattr(bot, "self_id", "") or 0))
        ),
        group_id=group_id,
    )


async def _latest_group_bot_id(session: Any, group_id: int) -> int | None:
    """最近一条入库消息所属的机器人，即真正在这个群里的那个连接。"""

    value = await session.scalar(
        select(GroupAgentMessage.bot_id)
        .where(GroupAgentMessage.group_id == group_id)
        .order_by(GroupAgentMessage.id.desc())
        .limit(1)
    )
    return int(value) if value is not None else None


def _order_bots_for_group(bots: list[Any], preferred_bot_id: int | None) -> list[Any]:
    """把群里真正在线的机器人排到首位。

    群锁按 (bot_id, group_id) 区分；主动发言若拿错机器人的锁，就无法与
    该群的对话 worker 互斥，两个路径会互相覆盖配置状态。
    """

    if preferred_bot_id is None:
        return list(bots)
    preferred = [
        bot
        for bot in bots
        if int(str(getattr(bot, "self_id", "") or 0)) == preferred_bot_id
    ]
    return preferred + [bot for bot in bots if bot not in preferred]


async def _admit(session: Any, candidate: Candidate, now: datetime) -> Admission | None:
    """读取上下文和正式投递共用同一检查，核实权限、额度、最后一句和会话位置。"""
    gid, bid = candidate.group_id, candidate.bot_id
    config = await session.get(GroupAgentConfig, gid)
    if (
        config is None
        or queue_size(gid, bid)
        or (
            not candidate.batch
            and (
                not config.proactive_enabled
                or current_conversation(bid, gid) is not None
            )
        )
        or day_count(config, now) >= config.daily_limit
        or not await agent_runtime_enabled(session, gid, config=config)
    ):
        return None
    anchor = await latest_message(session, gid, bid)
    if candidate.message_id is not None and anchor != candidate.message_id:
        return None
    if batch := candidate.batch:
        if (
            not config.short_conversation_enabled
            or not conversation_is_current(batch)
            or batch.bot_turns >= persona_behavior(config).max_followup_bot_turns
        ):
            return None
        return Admission(config, anchor, {"session_id": batch.session_id})
    return await admit_opening(session, config, candidate, now, anchor)


async def admit_opening(
    session: Any,
    config: GroupAgentConfig,
    candidate: Candidate,
    now: datetime,
    anchor: int | None,
) -> Admission | None:
    """两端的插话统一使用当前话轮、角色、心情和退避记录。"""
    window = candidate.window
    state = None if window else await _warmup_state(session, candidate.group_id, now)
    pick = evaluate_opportunity(
        config,
        activity_snapshot(config, now, window=window, warmup=state),
        now,
        pace=window.pace if window else None,
        actor=candidate.actor,
    )
    info = pick.summary()
    if window:
        info.update(window.pace.summary())
    elif state and state.last_human_at:
        info.update(
            unanswered=state.unanswered,
            idle_minutes=round((now - state.last_human_at).total_seconds() / 60, 1),
        )
    if pick.scene != candidate.scene:
        trace_event("policy", "本次暂不参与", status="skipped", output=info)
        return None
    if window and await active_backoff(session, config, now):
        trace_event("policy", "活跃插话仍在退避", status="skipped")
        return None
    return Admission(config, anchor, info, state)


async def active_backoff(session: Any, config: GroupAgentConfig, now: datetime) -> bool:
    """只读最近一次插话的跳过记录。不会阻止被点名、续聊，或重置冷场。"""
    since = now - timedelta(minutes=active_retry_minutes(config.cooldown_minutes))
    recent = await session.scalar(
        select(AgentAudit.id)
        .where(
            AgentAudit.group_id == config.group_id,
            AgentAudit.tool_name == "proactive_reply",
            AgentAudit.created_at > since,
            AgentAudit.arguments["scene"].as_string() == "active",
            AgentAudit.result.in_(("wait", "close", "error", "send_failed")),
        )
        .limit(1)
    )
    return recent is not None


async def _build_prompt(
    session: Any,
    candidate: Candidate,
    config: GroupAgentConfig,
    warmup: WarmupState | None,
) -> tuple[list[Any], dict[str, Any]] | None:
    batch = candidate.batch
    started = time.monotonic()
    context = await _load_context(
        session,
        candidate.group_id,
        config,
        candidate.bot_id,
        focus_user_ids=batch.user_ids
        if batch
        else [candidate.actor]
        if candidate.actor
        else None,
        compact_history=True,
        message_cutoff=batch.cutoff_at if batch else None,
        include_active_profiles=True,
        reference_at=batch.cutoff_at if batch else None,
        context_model=resolve_llm_request("agent_proactive").model,
        completion_reserve=max(_PROACTIVE_MIN_MAX_TOKENS, int(ai_config.ai_max_tokens)),
        context_token_limit=1600,
    )
    now = now_beijing()
    context["clock"] = clock_payload(now)
    if candidate.scene == "warmup":
        # 开一个面向全群的新话题时，不沿用上一次对某位成员的语气。
        context.pop("emotion_state", None)
    messages = context.get("messages") or []
    trace_event(
        "context",
        "群聊参与上下文",
        output={
            key: len(context.get(key) or [])
            for key in ("messages", "members", "memories", "relations", "bot_bonds")
        },
        duration_ms=(time.monotonic() - started) * 1000,
    )
    if candidate.message_id is not None:
        # 目标已被隐私、保留期或上下文预算排除时，不拿上一句顶替。
        if not messages or messages[-1].get("message_id") != candidate.message_id:
            trace_event("policy", "当前话轮已不可见", status="skipped")
            return None
        if messages[-1].get("mentions") or messages[-1].get("reply_to"):
            trace_event("policy", "当前消息已有明确交谈对象", status="skipped")
            return None
    prompt, _ = build_messages(
        persona=resolve_persona(config),
        tools=[],
        context=context,
        user_prompt="",
        speech_source=candidate.scene,
        user_prompt_parts=_build_user_prompt_parts(
            candidate.scene,
            config,
            turn=candidate.turn,
            warmup_state=warmup,
            now=now,
            pace=candidate.window.pace if candidate.window else None,
        ),
    )
    trace_event(
        "prompt",
        "群聊参与提示",
        output={"scene": candidate.scene, "messages": len(prompt)},
    )
    return prompt, context


async def _draft(
    candidate: Candidate,
    config: GroupAgentConfig,
    context: dict[str, Any],
    raw: str | None,
) -> Draft:
    """只把可说且没有撞重的内容交给统一出站层准备，尚未产生投递。"""
    decision = _apply_persona_behavior_to_decision(
        config, _decide_proactive_reply(raw or "")
    )
    plan = build_runtime_speech_plan(
        text=decision.text,
        segments=decision.segments,
        persona=resolve_persona(config),
        context=context,
        source=candidate.scene,
        action=decision.action,
        target_user_id=decision.target_user_id,
        suggested_topic=decision.topic
        or (candidate.batch.topic if candidate.batch else None),
        reason=decision.reason,
        confidence=decision.confidence,
    )
    if not raw:
        reason, code = _llm_failure_reason()
        return Draft(plan, "error", reason, error_code=code)
    if not decision.should_speak:
        return Draft(plan, decision.action, decision.reason)
    if (
        _near_duplicate_of(
            plan.visible_text or decision.history_text, _recent_reply_texts(config)
        )
        is not None
    ):
        return Draft(plan, "wait", "近期回复撞重")
    try:
        async with get_session() as session:
            parts = await _prepare_proactive_message(
                plan,
                session=session,
                group_id=candidate.group_id,
                recent_speech=_recent_proactive_lines(config),
                emotion_state=context.get("emotion_state"),
                split=True,
            )
    except SQLAlchemyError:
        raise
    except Exception as exc:  # noqa: BLE001
        return Draft(plan, "wait", "主动消息计划无效", error_code=type(exc).__name__)
    return Draft(plan, "speak", decision.reason, parts)


async def _record_delivery(
    session: Any,
    candidate: Candidate,
    admission: Admission,
    plan: SpeechPlan,
    delivery: DeliveryOutcome,
) -> str:
    """仅计一次额度，发出的每一条按真实回执入库。回执不明不开启续聊。"""
    config = admission.config
    result = delivery.combined()
    now = now_beijing()
    topic = plan.topic or (
        candidate.batch.topic if candidate.batch else config.active_topic
    )
    followup_enabled = config.short_conversation_enabled
    max_turns = persona_behavior(config).max_followup_bot_turns
    if result.sent:
        apply_speech_topic(config, plan)
        if (
            plan.emotion is not None
            and candidate.actor is not None
            and plan.target.user_id in (None, candidate.actor)
        ):
            config.emotion_state = update_emotion_state(
                config.emotion_state,
                plan.emotion,
                now=now,
                actor=candidate.actor,
            )
    await _apply_result(
        session,
        config,
        now=now,
        send_result=result,
        history_text=plan.visible_text,
        day_count=day_count(config, now),
        bot_id=candidate.bot_id,
        scene=candidate.scene,
        reason=plan.reason,
        session_turn=candidate.turn,
        target_user_id=plan.target.user_id,
        confidence=plan.confidence,
        topic=topic,
        extra=admission.facts,
        delivery=delivery,
    )
    await session.commit()
    if not result.sent:
        return "delivery_unknown"
    if followup_enabled:
        mark_bot_reply(
            candidate.bot_id,
            candidate.group_id,
            topic=topic,
            source=candidate.scene,
            preserve_pending=candidate.batch is not None,
            max_bot_turns=max_turns,
        )
    return "speak"


async def _complete_turn(
    session: Any, candidate: Candidate, admission: Admission, bot: Any, draft: Draft
) -> str:
    gid = candidate.group_id
    plan = draft.plan
    action, reason, error = draft.action, draft.reason, draft.error_code
    if draft.prepared is not None:
        try:
            delivery = await _deliver_proactive(
                bot,
                gid,
                draft.prepared,
                session=session,
                source="followup" if candidate.batch else "proactive",
            )
        except SQLAlchemyError:
            raise
        except Exception as exc:  # noqa: BLE001
            action, reason, error = "send_failed", "群消息发送失败", type(exc).__name__
        else:
            if delivery.ends_turn:
                return await _record_delivery(
                    session, candidate, admission, plan, delivery
                )
            action, reason = "send_failed", "群消息未送达"
    trace_speech_decision(
        plan,
        participation_action=action,
        status="failed" if action in {"error", "send_failed"} else "skipped",
    )
    _add_participation_audit(
        session,
        gid,
        scene=candidate.scene,
        action=action,
        session_turn=candidate.turn,
        reason=reason,
        target_user_id=plan.target.user_id,
        confidence=plan.confidence,
        **admission.facts,
        **({"error_code": error} if error else {}),
    )
    await session.commit()
    return action


async def _read_turn(
    candidate: Candidate,
) -> tuple[Admission, list[Any], dict[str, Any]] | None:
    async with get_session() as session:
        now = now_beijing()
        admission = await _admit(session, candidate, now)
        if admission is None:
            return None
        config = admission.config
        if candidate.window and not pause.try_probe(candidate.group_id):
            trace_event("policy", "一分钟内已评估过插话", status="skipped")
            return None
        if candidate.batch and not begin_followup_evaluation(candidate.batch):
            return None
        trace_event(
            "policy",
            "发言时机",
            output={**admission.facts, **persona_behavior(config).as_dict()},
        )
        prepared = await _build_prompt(session, candidate, config, admission.warmup)
        return (admission, *prepared) if prepared is not None else None


async def _process_candidate_impl(candidate: Candidate, bots: list[Any]) -> str:
    gid, bid = candidate.group_id, candidate.bot_id
    ordered = _order_bots_for_group(bots, bid)
    if not ordered or int(ordered[0].self_id) != bid:
        return "close"
    # 锁只保护现场快照与提交。推理和准备消息期间允许显式呼叫先走。
    lock = group_lock(gid, bid)
    with pause.watch(gid) as changed:
        async with background_slots:
            async with lock:
                turn = None if changed.is_set() else await _read_turn(candidate)
            if changed.is_set():
                return "interrupted"
            if turn is None:
                return "skipped"
            admission, prompt, context = turn
            started = time.monotonic()
            raw = await _generate_proactive_reply(prompt, group_id=gid)
            trace_event(
                "llm",
                "群聊参与判断",
                status="success" if raw else "failed",
                duration_ms=(time.monotonic() - started) * 1000,
            )
            if changed.is_set():
                return "interrupted"
            draft = await _draft(candidate, admission.config, context, raw)
        async with lock, get_session() as session:
            fresh = await _admit(session, candidate, now_beijing())
            if changed.is_set() or fresh is None or fresh.version != admission.version:
                if isinstance(draft.prepared, PreparedSpeechParts):
                    discard_prepared(draft.prepared.messages)
                trace_event(
                    "policy", "新消息、会话或开关变化，放弃本次草稿", status="skipped"
                )
                return "interrupted"
            return await _complete_turn(session, candidate, fresh, ordered[0], draft)


async def _process_candidate(candidate: Candidate, bots: list[Any]) -> None:
    started = time.monotonic()
    outcome = "error"
    scene, batch = candidate.scene, candidate.batch
    trigger = {
        "warmup": "proactive_warmup",
        "active": "proactive_interject",
        "followup": "conversation_followup",
    }[scene]
    trace = begin_execution_trace(
        candidate.group_id,
        mode="proactive",
        source="runtime",
        trigger_source=trigger,
        message_id=candidate.message_id,
    )
    token = bind_execution_trace(trace)
    try:
        trace_event(
            "intake",
            "群聊参与候选",
            output={"scene": scene, "turn": candidate.turn, "trigger_source": trigger},
        )
        outcome = await _process_candidate_impl(candidate, bots)
    except Exception:  # noqa: BLE001
        logger.exception("群 %s 自动参与失败", candidate.group_id)
    finally:
        if batch and outcome not in {"interrupted", "skipped"}:
            finish_followup_evaluation(batch, outcome)
        duration = max(time.monotonic() - started, 0.0)
        trace_event(
            "turn",
            "群聊参与结束",
            status="failed"
            if outcome in {"error", "send_failed"}
            else "skipped"
            if outcome in {"wait", "close", "interrupted", "skipped"}
            else "success",
            output={"outcome": outcome},
            duration_ms=duration * 1000,
        )
        finish_execution_trace(trace, outcome=outcome)
        reset_execution_trace(token)
        try:
            from ...metrics import record_agent_turn

            record_agent_turn(
                "followup" if batch else "proactive",
                outcome,
                duration,
                queue_wait_seconds=max(
                    (now_beijing() - batch.cutoff_at).total_seconds() - duration, 0.0
                )
                if batch
                else 0.0,
            )
        except Exception:  # noqa: BLE001
            dbg_exc("群聊参与指标上报失败(忽略)")


async def _process_followup(batch: ConversationBatch) -> None:
    bot_id, group_id = batch.key
    await _process_candidate(
        Candidate(group_id, bot_id, batch=batch), list(get_bots().values())
    )


async def _tick() -> None:
    prune_expired_conversations()
    bots = [bot for bot in get_bots().values() if bot is not None]
    if not bots:
        return
    async with get_session() as session:
        candidates = await _collect_candidates(session, now_beijing())
    await asyncio.gather(
        *(_process_candidate(candidate, bots) for candidate in candidates)
    )


set_followup_handler(_process_followup)


@get_driver().on_startup
async def _restore_jobs() -> None:
    dbg("Agent 定时任务启动检查: yawn_core_agent:tick / compact / compact_fast")
    if scheduler.get_job("yawn_core_agent:tick") is None:
        scheduler.add_job(
            _tick,
            "interval",
            minutes=1,
            id="yawn_core_agent:tick",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=60,
        )
        dbg("已注册定时任务 yawn_core_agent:tick(每分钟冷场扫描)")
    if scheduler.get_job("yawn_core_agent:compact") is None:
        scheduler.add_job(
            _compact_tick,
            "cron",
            hour=3,
            minute=30,
            id="yawn_core_agent:compact",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            kwargs={"force": True, "cleanup": True},
        )
        dbg("已注册定时任务 yawn_core_agent:compact(每日 03:30 记忆整理兜底)")
    # 每分钟廉价扫描；高流量 16 条触发，稀疏群最老待处理消息 8 分钟触发。
    if scheduler.get_job("yawn_core_agent:compact_fast") is None:
        scheduler.add_job(
            _compact_tick,
            "interval",
            minutes=1,
            id="yawn_core_agent:compact_fast",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        dbg("已注册定时任务 yawn_core_agent:compact_fast(每分钟近实时整理扫描)")
    startup_task = asyncio.create_task(_compact_tick(force=True))
    _STARTUP_TASKS.add(startup_task)
    startup_task.add_done_callback(_STARTUP_TASKS.discard)


@get_driver().on_shutdown
async def _shutdown_jobs() -> None:
    await pause.shutdown()
    await shutdown_conversations()
    for task in list(_STARTUP_TASKS):
        task.cancel()
    if _STARTUP_TASKS:
        await asyncio.gather(*_STARTUP_TASKS, return_exceptions=True)
    _STARTUP_TASKS.clear()


__all__ = [
    "_MEMORY_TRIGGER_COUNT",
    "_memory_due",
    "schedule_interjection",
    "should_proactively_speak",
]
