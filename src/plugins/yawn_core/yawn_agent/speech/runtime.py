# ruff: noqa: TID252, E501,PLR0913
"""Common speech runtime shared by dialogue, proactive and WebUI dry-runs."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..context.history import EffectiveTurn, effective_turn_from_context
from ..context.topic_state import resolve_topic_transition, topic_state_from_prompt
from ..group.turn_taking import plan_turn_taking
from ..runtime.execution_trace import trace_event
from .act import plan_speech_act
from .plan import (
    SPEECH_SCENE_TOOL_RESULT,
    SpeechPlan,
    SpeechStyle,
    SpeechTarget,
    speech_plan_from_segments,
    speech_plan_from_text,
)
from .policy import (
    classify_response_complexity,
    resolve_speech_scene,
    resolve_speech_style,
)
from .quality import finalize_speech_plan
from .rhythm import strip_rhythm_markup


def _turn_text(current_turn: object, fallback: str) -> str:
    if isinstance(current_turn, dict):
        return str(current_turn.get("content") or fallback)
    prompt_dict = getattr(current_turn, "prompt_dict", None)
    if callable(prompt_dict):
        payload = prompt_dict()
        if isinstance(payload, dict):
            return str(payload.get("content") or fallback)
    return fallback


def _interaction_task_reason(effective: EffectiveTurn) -> str:
    kind = effective.interaction_kind
    if kind == "repair_ping":
        return "primary 是催促/未回应，support 中检测到对 Bot 表达的纠正；优先修复互动，不恢复更早任务。"
    if kind == "repair":
        return "当前主要内容是在纠正 Bot 的表达、理解或行为；本轮优先 repair。"
    if kind == "ping_ack":
        return "当前主要内容只是叫人、催促或确认 Bot 是否在线；先做短存在感回应。"
    if kind == "resume_task":
        return "纯触发恢复了最近一个仍可继续的用户任务；只恢复 resumed_task，不拼接其它历史。"
    return "当前消息本身包含有效语义正文，直接作为本轮 primary。"


def _interaction_media_reason(effective: EffectiveTurn) -> str:
    if effective.media_binding:
        if effective.media_message_ids:
            ids = ", ".join(str(item) for item in effective.media_message_ids)
            return f"primary 明确指向媒体，因此允许恢复该语义回合内的历史媒体候选：{ids}。"
        return "primary 明确指向媒体，因此允许媒体解析层恢复相关历史媒体。"
    if effective.interaction_kind in {"repair", "repair_ping", "ping_ack"}:
        return "这是互动修复/催促回合，media_binding=false；不会因为更早出现过图片就重新绑定图片。"
    return "primary 没有明确指向历史媒体，media_binding=false。"


def _interaction_length_reason(
    *,
    act: str,
    complexity: str,
    style: SpeechStyle,
) -> str:
    target = (
        f"{style.soft_target_chars} 字"
        if style.soft_target_chars is not None
        else "不设统一软字数"
    )
    return (
        f"长度由 act={act} + complexity={complexity} + Persona verbosity={style.verbosity} "
        f"共同决定；本轮软目标为 {target}。"
    )


def _interaction_plan_payload(
    effective: EffectiveTurn | None,
    *,
    act: str,
    complexity: str,
    style: SpeechStyle,
) -> dict[str, Any]:
    if effective is None:
        return {
            "kind": "proactive",
            "primary": "",
            "support": [],
            "resumed_task": None,
            "media_binding": False,
            "message_ids": [],
            "media_message_ids": [],
            "speech_act": act,
            "response_complexity": complexity,
            "soft_target_chars": style.soft_target_chars,
            "budget_basis": "act+complexity+persona",
            "why": {
                "task": "主动/续聊场景没有被动 Effective Turn；由主动参与策略决定本轮任务。",
                "media": "主动参与默认不从被动 Effective Turn 恢复历史媒体。",
                "length": _interaction_length_reason(
                    act=act,
                    complexity=complexity,
                    style=style,
                ),
            },
        }
    return {
        "kind": effective.interaction_kind,
        "primary": effective.primary,
        "support": list(effective.support),
        "resumed_task": effective.resumed_task,
        "media_binding": effective.media_binding,
        "message_ids": list(effective.message_ids),
        "media_message_ids": list(effective.media_message_ids),
        "speech_act": act,
        "response_complexity": complexity,
        "soft_target_chars": style.soft_target_chars,
        "budget_basis": "act+complexity+persona",
        "why": {
            "task": _interaction_task_reason(effective),
            "media": _interaction_media_reason(effective),
            "length": _interaction_length_reason(
                act=act,
                complexity=complexity,
                style=style,
            ),
        },
    }


def _interaction_plan_summary(plan: dict[str, Any]) -> str:
    if not plan:
        return ""
    why = plan.get("why")
    reasons = why if isinstance(why, dict) else {}
    kind = str(plan.get("kind") or "unknown")
    primary = str(plan.get("primary") or "").strip()
    task = str(reasons.get("task") or "").strip()
    media = str(reasons.get("media") or "").strip()
    length = str(reasons.get("length") or "").strip()
    head = f"Interaction Plan：kind={kind}"
    if primary:
        head += f"；primary={primary[:120]}"
    parts = [head]
    if task:
        parts.append(f"任务：{task}")
    if media:
        parts.append(f"媒体：{media}")
    if length:
        parts.append(f"长度：{length}")
    return " ".join(parts)


def build_runtime_speech_plan(
    *,
    text: object = "",
    segments: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    persona: dict[str, Any] | None,
    current_turn: Any = None,
    context: dict[str, Any] | None = None,
    source: str | None = None,
    after_tool: bool = False,
    action: str = "speak",
    target_user_id: int | None = None,
    reply_to_message_id: int | None = None,
    suggested_topic: object = None,
    reason: str = "",
    confidence: float = 1.0,
    verified_tools: frozenset[str] | set[str] | None = None,
) -> SpeechPlan:
    resolved_context = context or {}
    scene = (
        SPEECH_SCENE_TOOL_RESULT
        if after_tool
        else resolve_speech_scene(current_turn, source=source)
    )
    effective_turn = (
        effective_turn_from_context(current_turn, resolved_context)
        if current_turn is not None
        else None
    )
    act_plan = plan_speech_act(
        current_turn,
        scene=scene,
        effective_turn=effective_turn,
    )
    complexity = classify_response_complexity(
        current_turn,
        act=act_plan.act,
        effective_turn=effective_turn,
    )
    style = resolve_speech_style(
        persona,
        scene=scene,
        act=act_plan.act,
        complexity=complexity,
    )
    interaction_plan = _interaction_plan_payload(
        effective_turn,
        act=act_plan.act,
        complexity=complexity,
        style=style,
    )
    turn_plan = plan_turn_taking(current_turn, scene=scene, context=resolved_context)
    topic_state = topic_state_from_prompt(resolved_context.get("topic_state"))
    transition = resolve_topic_transition(
        topic_state,
        current_text=(
            effective_turn.primary
            if effective_turn is not None and effective_turn.primary
            else _turn_text(current_turn, strip_rhythm_markup(text))
        ),
        suggested_topic=strip_rhythm_markup(suggested_topic),
        close=str(action).lower() == "close" or act_plan.act == "close",
    )
    target = SpeechTarget(
        user_id=target_user_id,
        reply_to_message_id=reply_to_message_id,
    )
    common = {
        "scene": scene,
        "style": style,
        "target": target,
        "reason": reason,
        "confidence": confidence,
        "action": action,
        "act": act_plan.act,
        "turn_pressure": turn_plan.pressure,
        "topic": transition.label,
        "topic_action": transition.action,
        "interaction_plan": interaction_plan,
    }
    plan = (
        speech_plan_from_segments(segments, **common)
        if segments
        else speech_plan_from_text(text, **common)
    )
    if verified_tools is None:
        return plan
    return replace(plan, verified_tools=tuple(sorted(verified_tools)))


def trace_speech_decision(
    plan: SpeechPlan,
    *,
    emotion_state: object = None,
    participation_action: str | None = None,
    status: str | None = None,
    trace: Any = None,
) -> SpeechPlan:
    resolved = finalize_speech_plan(plan, autofix=False)
    output = resolved.trace_payload()
    if emotion_state not in (None, {}, ""):
        output["emotion"] = emotion_state
    if participation_action:
        output["participation_action"] = participation_action
    trace_event(
        "speech",
        "发言决策",
        status=status or ("planned" if resolved.should_speak else "skipped"),
        output=output,
        detail=(
            "SpeechPlan 已确定，但尚未执行 OneBot 发送。"
            if resolved.should_speak
            else "策略决定本轮不产生用户可见发言。"
        ),
        trace=trace,
    )
    return resolved


def speech_simulation_payload(
    plan: SpeechPlan,
    *,
    emotion_state: object = None,
    should_speak: bool | None = None,
    preview_only: bool = False,
    user_text: str = "",
    recent_texts: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    resolved = finalize_speech_plan(
        plan,
        user_text=user_text,
        recent_texts=recent_texts,
        autofix=not preview_only,
    )
    payload = resolved.trace_payload()
    interaction_summary = _interaction_plan_summary(resolved.interaction_plan)
    existing_reason = str(payload.get("reason") or "").strip()
    if interaction_summary:
        payload["reason"] = (
            f"{existing_reason}；{interaction_summary}"
            if existing_reason
            else interaction_summary
        )
    payload.update(
        {
            "status": "policy_only" if preview_only else "final",
            "should_speak": resolved.should_speak
            if should_speak is None
            else should_speak,
            "text": resolved.visible_text,
            "segments": [dict(item) for item in resolved.segments],
            "emotion": emotion_state,
        }
    )
    return payload


def _sticker_label(group: list[dict[str, Any]]) -> str:
    """预览里把表情包那一条写成 [表情包: 名字]（还没按策略解析，只看模型写的名字）。"""

    for item in group:
        if item.get("type") == "sticker":
            return f"[表情包: {str(item.get('name') or '').strip()}]"
        if item.get("type") == "reaction":
            return f"[表情包: {str(item.get('reaction_id') or '').strip()}]"
    return ""


def rhythm_preview(
    *,
    text: object = "",
    segments: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    style: SpeechStyle | None = None,
    scene: str = "conversation",
    emotion: object = None,
) -> dict[str, Any]:
    """调试页用：这段模型输出真发出去会拆成几条、每条前停多久（不发送）。"""

    from .rhythm import (
        RHYTHM_LABELS,
        plan_group_rhythm,
        plan_text_rhythm,
        rhythm_settings,
        segment_groups,
    )

    plan = (
        speech_plan_from_segments(segments, scene=scene, style=style)
        if segments
        else speech_plan_from_text(text, scene=scene, style=style)
    )
    resolved = finalize_speech_plan(plan, autofix=True)
    if resolved.segments:
        groups = segment_groups(resolved.segments)
        rhythm = plan_group_rhythm(
            [
                "".join(
                    str(item.get("text") or "")
                    for item in group
                    if item.get("type") == "text"
                )
                or _sticker_label(group)
                or "[消息段]"
                for group in groups
            ],
            declared=resolved.rhythm,
            style=resolved.style,
            emotion=emotion,
        )
    else:
        rhythm = plan_text_rhythm(
            resolved.text,
            parts=resolved.parts,
            declared=resolved.rhythm,
            scene=resolved.scene,
            act=resolved.act,
            complexity=resolved.style.response_complexity,
            style=resolved.style,
            emotion=emotion,
        )
    return {
        "rhythm": rhythm.rhythm,
        "rhythmLabel": RHYTHM_LABELS.get(rhythm.rhythm, rhythm.rhythm),
        "declared": rhythm.declared,
        "source": rhythm.source,
        "spreadMs": round(rhythm.spread_seconds * 1000),
        "parts": rhythm.preview(),
        "settings": rhythm_settings().as_dict(),
    }


__all__ = [
    "build_runtime_speech_plan",
    "rhythm_preview",
    "speech_simulation_payload",
    "trace_speech_decision",
]
