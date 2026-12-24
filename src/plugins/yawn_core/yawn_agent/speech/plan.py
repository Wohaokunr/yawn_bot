# ruff: noqa: TID252, E501,PLR0913
"""Unified user-visible speech plan shared by dialogue and proactive paths.

A SpeechPlan describes *what the Agent intends to say* before OneBot-specific
validation and delivery. It deliberately contains no raw CQ/OneBot payload;
`outbound.py` remains the only protocol boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from ..stickers.markup import expand_sticker_segments, has_sticker_markup
from .rhythm import (
    BREAK_SEGMENT_TYPE,
    RHYTHM_AUTO,
    declared_emotion,
    normalize_rhythm,
    parse_rhythm_markup,
    split_segment_markup,
)

if TYPE_CHECKING:
    from .emotion import EmotionLabel

SPEECH_SCENE_DIRECT_REPLY = "direct_reply"
SPEECH_SCENE_REPLY_THREAD = "reply_thread"
SPEECH_SCENE_CONVERSATION = "conversation"
SPEECH_SCENE_ACTIVE_INTERJECT = "active_interject"
SPEECH_SCENE_WARMUP = "warmup"
SPEECH_SCENE_FOLLOWUP = "followup"
SPEECH_SCENE_TOOL_RESULT = "tool_result"
SPEECH_SCENE_REACTION = "reaction"
SPEECH_SCENE_FALLBACK = "fallback"

SPEECH_SCENES = frozenset(
    {
        SPEECH_SCENE_DIRECT_REPLY,
        SPEECH_SCENE_REPLY_THREAD,
        SPEECH_SCENE_CONVERSATION,
        SPEECH_SCENE_ACTIVE_INTERJECT,
        SPEECH_SCENE_WARMUP,
        SPEECH_SCENE_FOLLOWUP,
        SPEECH_SCENE_TOOL_RESULT,
        SPEECH_SCENE_REACTION,
        SPEECH_SCENE_FALLBACK,
    }
)


def normalize_speech_scene(value: object) -> str:
    scene = str(value or "").strip().lower()
    aliases = {
        "active": SPEECH_SCENE_ACTIVE_INTERJECT,
        "proactive_active": SPEECH_SCENE_ACTIVE_INTERJECT,
        "proactive_interject": SPEECH_SCENE_ACTIVE_INTERJECT,
        "proactive_warmup": SPEECH_SCENE_WARMUP,
        "short_conversation": SPEECH_SCENE_FOLLOWUP,
        "tool": SPEECH_SCENE_TOOL_RESULT,
    }
    scene = aliases.get(scene, scene)
    return scene if scene in SPEECH_SCENES else SPEECH_SCENE_CONVERSATION


@dataclass(frozen=True, slots=True)
class SpeechTarget:
    """Known current-group target facts; never an arbitrary model identifier."""

    user_id: int | None = None
    reply_to_message_id: int | None = None


@dataclass(frozen=True, slots=True)
class SpeechStyle:
    """Bounded Persona-derived voice controls for one speech scene."""

    warmth: int = 2
    humor: int = 1
    verbosity: int = 1
    expressiveness: int = 1
    soft_target_chars: int | None = None
    response_complexity: str = "normal"
    allow_spontaneous_reaction: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "warmth": self.warmth,
            "humor": self.humor,
            "verbosity": self.verbosity,
            "expressiveness": self.expressiveness,
            "softTargetChars": self.soft_target_chars,
            "responseComplexity": self.response_complexity,
            "allowSpontaneousReaction": self.allow_spontaneous_reaction,
        }


@dataclass(frozen=True, slots=True)
class SpeechQualityIssue:
    code: str
    detail: str
    severity: str = "info"
    autofixed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "detail": self.detail,
            "severity": self.severity,
            "autofixed": self.autofixed,
        }


@dataclass(frozen=True, slots=True)
class SpeechPlan:
    """Protocol-independent plan for one user-visible Agent utterance."""

    action: str = "speak"
    scene: str = SPEECH_SCENE_CONVERSATION
    text: str = ""
    segments: tuple[dict[str, Any], ...] = ()
    target: SpeechTarget = field(default_factory=SpeechTarget)
    style: SpeechStyle = field(default_factory=SpeechStyle)
    reason: str = ""
    confidence: float = 1.0
    act: str = "continue"
    turn_pressure: str = "low"
    topic: str | None = None
    topic_action: str = "continue"
    interaction_plan: dict[str, Any] = field(default_factory=dict)
    issues: tuple[SpeechQualityIssue, ...] = ()
    # 本轮真实成功的工具名；None 表示调用方不提供（主动发言、调试等），
    # 此时不做“已完成”声明核验。
    verified_tools: tuple[str, ...] | None = None
    # 模型用 ||| 标出的分条（≥2 条时才有值；text 是它们用换行拼起来的全文）
    # 和模型声明的发送节奏（auto/block/split/burst/pop），由 speech_rhythm 解析。
    parts: tuple[str, ...] = ()
    rhythm: str = RHYTHM_AUTO
    emotion: EmotionLabel | None = None

    @property
    def should_speak(self) -> bool:
        return self.action == "speak" and (bool(self.text.strip()) or bool(self.segments))

    @property
    def visible_text(self) -> str:
        if self.text.strip():
            return self.text.strip()
        return "".join(
            "\n"
            if str(item.get("type") or "") == BREAK_SEGMENT_TYPE
            else str(item.get("text") or "")
            for item in self.segments
            if str(item.get("type") or "").strip().lower() in {"text", BREAK_SEGMENT_TYPE}
        ).strip()

    @property
    def part_count(self) -> int:
        if self.segments:
            return 1 + sum(
                1 for item in self.segments if item.get("type") == BREAK_SEGMENT_TYPE
            )
        return max(len(self.parts), 1 if self.text.strip() else 0)

    def with_content(
        self,
        *,
        text: str | None = None,
        segments: tuple[dict[str, Any], ...] | None = None,
        issues: tuple[SpeechQualityIssue, ...] | None = None,
        parts: tuple[str, ...] | None = None,
    ) -> SpeechPlan:
        return replace(
            self,
            text=self.text if text is None else text,
            segments=self.segments if segments is None else segments,
            issues=self.issues if issues is None else issues,
            parts=self.parts if parts is None else parts,
        )

    def trace_payload(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "scene": self.scene,
            "target_user_id": self.target.user_id,
            "reply_to_message_id": self.target.reply_to_message_id,
            "text_chars": len(self.visible_text),
            "segment_types": [
                str(item.get("type") or "")
                for item in self.segments
                if item.get("type") != BREAK_SEGMENT_TYPE
            ],
            "rhythm": self.rhythm,
            "emotion": self.emotion,
            "parts": self.part_count,
            "style": self.style.as_dict(),
            "act": self.act,
            "turn_pressure": self.turn_pressure,
            "topic": self.topic,
            "topic_action": self.topic_action,
            "reason": self.reason,
            "interaction_plan": dict(self.interaction_plan),
            "quality": [item.as_dict() for item in self.issues],
            **(
                {"verified_tools": list(self.verified_tools)}
                if self.verified_tools is not None
                else {}
            ),
            "confidence": max(0.0, min(float(self.confidence), 1.0)),
        }


def speech_plan_from_text(
    text: object,
    *,
    scene: object = SPEECH_SCENE_CONVERSATION,
    style: SpeechStyle | None = None,
    target: SpeechTarget | None = None,
    reason: str = "",
    confidence: float = 1.0,
    action: str = "speak",
    act: str = "continue",
    turn_pressure: str = "low",
    topic: str | None = None,
    topic_action: str = "continue",
    interaction_plan: dict[str, Any] | None = None,
    rhythm: object = RHYTHM_AUTO,
) -> SpeechPlan:
    if has_sticker_markup(text):
        # [表情:名字] 要自成一条消息，走结构化消息段路径（sticker 伪段 + break）。
        return speech_plan_from_segments(
            [{"type": "text", "text": str(text or "")}],
            scene=scene,
            style=style,
            target=target,
            reason=reason,
            confidence=confidence,
            action=action,
            act=act,
            turn_pressure=turn_pressure,
            topic=topic,
            topic_action=topic_action,
            interaction_plan=interaction_plan,
            rhythm=rhythm,
        )
    markup = parse_rhythm_markup(text)
    declared = normalize_rhythm(rhythm)
    return SpeechPlan(
        scene=normalize_speech_scene(scene),
        text=markup.text if markup.marked or markup.rhythm != RHYTHM_AUTO else str(text or ""),
        parts=markup.parts,
        emotion=declared_emotion(text),
        rhythm=declared if declared != RHYTHM_AUTO else markup.rhythm,
        style=style or SpeechStyle(),
        target=target or SpeechTarget(),
        reason=str(reason or "")[:240],
        confidence=max(0.0, min(float(confidence), 1.0)),
        action=str(action or "speak").strip().lower() or "speak",
        act=str(act or "continue").strip().lower() or "continue",
        turn_pressure=str(turn_pressure or "low").strip().lower() or "low",
        topic=str(topic or "").strip()[:240] or None,
        topic_action=str(topic_action or "continue").strip().lower() or "continue",
        interaction_plan=dict(interaction_plan or {}),
    )


def speech_plan_from_segments(
    segments: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    scene: object = SPEECH_SCENE_CONVERSATION,
    style: SpeechStyle | None = None,
    target: SpeechTarget | None = None,
    reason: str = "",
    confidence: float = 1.0,
    action: str = "speak",
    act: str = "continue",
    turn_pressure: str = "low",
    topic: str | None = None,
    topic_action: str = "continue",
    interaction_plan: dict[str, Any] | None = None,
    rhythm: object = RHYTHM_AUTO,
) -> SpeechPlan:
    expanded, _stickers = expand_sticker_segments(
        [dict(item) for item in segments if isinstance(item, dict)]
    )
    safe_segments, tagged = split_segment_markup(list(expanded))
    declared = normalize_rhythm(rhythm)
    return SpeechPlan(
        scene=normalize_speech_scene(scene),
        segments=safe_segments,
        emotion=declared_emotion(next((s.get("text") for s in segments if s.get("type") == "text"), "")),
        rhythm=declared if declared != RHYTHM_AUTO else tagged,
        style=style or SpeechStyle(),
        target=target or SpeechTarget(),
        reason=str(reason or "")[:240],
        confidence=max(0.0, min(float(confidence), 1.0)),
        action=str(action or "speak").strip().lower() or "speak",
        act=str(act or "continue").strip().lower() or "continue",
        turn_pressure=str(turn_pressure or "low").strip().lower() or "low",
        topic=str(topic or "").strip()[:240] or None,
        topic_action=str(topic_action or "continue").strip().lower() or "continue",
        interaction_plan=dict(interaction_plan or {}),
    )


__all__ = [
    "SPEECH_SCENES",
    "SPEECH_SCENE_ACTIVE_INTERJECT",
    "SPEECH_SCENE_CONVERSATION",
    "SPEECH_SCENE_DIRECT_REPLY",
    "SPEECH_SCENE_FALLBACK",
    "SPEECH_SCENE_FOLLOWUP",
    "SPEECH_SCENE_REACTION",
    "SPEECH_SCENE_REPLY_THREAD",
    "SPEECH_SCENE_TOOL_RESULT",
    "SPEECH_SCENE_WARMUP",
    "SpeechPlan",
    "SpeechQualityIssue",
    "SpeechStyle",
    "SpeechTarget",
    "normalize_speech_scene",
    "speech_plan_from_segments",
    "speech_plan_from_text",
]
