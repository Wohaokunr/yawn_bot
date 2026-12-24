# ruff: noqa: TID252
"""短时表达只来自模型的结构化发言计划，不分析消息字面，不记录原话。

群里只保留最后一次表达的来源，对别的发言人不中转。私聊复用相同的衰减和投影。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

from ..context.models import as_beijing, now_beijing

EMOTION_SCHEMA_VERSION = 1
EMOTION_HALF_LIFE_MINUTES = 35.0
EMOTION_PRUNE_AFTER_MINUTES = 180.0
_MAX_EVENT_COUNT = 9999
_NEUTRAL_LABEL_THRESHOLD = 0.08
_PRUNE_INTENSITY_THRESHOLD = 0.025
_VISIBLE_EXPRESSION_THRESHOLD = 0.12

EmotionLabel = Literal[
    "neutral",
    "warm",
    "amused",
    "curious",
    "concerned",
    "guarded",
    "irritated",
]

_LABELS: dict[EmotionLabel, str] = {
    "neutral": "平静",
    "warm": "亲和",
    "amused": "愉快",
    "curious": "好奇",
    "concerned": "关切",
    "guarded": "谨慎",
    "irritated": "轻微不耐",
}

_EXPRESSION_HINTS: dict[str, str] = {
    "neutral": "保持原来的说话方式。",
    "warm": "顺着他刚说的细节接一句，省掉客套的开场。",
    "amused": "笑点还在就沿着梗接半句，气氛变了就收住。",
    "curious": "对新提到的具体细节感兴趣，留白也可以，别连着追问。",
    "concerned": "放慢一点，先接住他在意的那件事。没求建议时别急着开清单。",
    "guarded": "留些距离，拿不准就说拿不准，别跟着起哄。",
    "irritated": "可以简短说清分寸，到此为止，不得攻击、羞辱或报复。",
}

# 这里只定义发言协议的枚举及其力度。绝不对成员的消息做匹配。
EXPRESSION_CODES: dict[str, EmotionLabel] = {name: key for key, name in _LABELS.items()}
_EMOTION_VALUES = {
    "warm": (0.55, 0.35, 0.62),
    "amused": (0.66, 0.68, 0.72),
    "curious": (0.15, 0.50, 0.48),
    "concerned": (-0.20, 0.36, 0.70),
    "guarded": (-0.18, 0.45, 0.46),
    "irritated": (-0.55, 0.68, 0.62),
}
EXPRESSION_INSTRUCTION = (
    "结合整段来往和这句话实际指向，选你此刻的反应，写在节奏标签里，如【节奏:整段|关切】。"
    "可选" + "、".join(EXPRESSION_CODES) + "。看不准就省略，事情已翻篇选平静。"
    "只标自己的感受，别把引述、玩笑、对事情的抱怨当成针对你。"
    "上轮情绪只作余韵，当前话题、对方明确的分寸优先，别解释这些标签。"
)


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(float(value), high))


def _parse_datetime(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return as_beijing(parsed)


@dataclass(frozen=True, slots=True)
class EmotionSnapshot:
    label: EmotionLabel
    valence: float
    arousal: float
    intensity: float
    updated_at: datetime | None
    source: str
    reason: str
    event_count: int
    age_minutes: float

    @property
    def display_label(self) -> str:
        return _LABELS[self.label]

    def storage_payload(self, *, updated_at: datetime | None = None) -> dict[str, Any]:
        timestamp = updated_at or self.updated_at or now_beijing()
        return {
            "schema_version": EMOTION_SCHEMA_VERSION,
            "label": self.label,
            "valence": round(_clamp(self.valence), 4),
            "arousal": round(_clamp(self.arousal, 0.0, 1.0), 4),
            "intensity": round(_clamp(self.intensity, 0.0, 1.0), 4),
            "updated_at": timestamp.isoformat(),
            "source": self.source[:32],
            "reason": self.reason[:80],
            "event_count": min(max(int(self.event_count), 0), _MAX_EVENT_COUNT),
        }


def neutral_emotion() -> EmotionSnapshot:
    return EmotionSnapshot(
        label="neutral",
        valence=0.0,
        arousal=0.15,
        intensity=0.0,
        updated_at=None,
        source="none",
        reason="",
        event_count=0,
        age_minutes=0.0,
    )


def resolve_emotion_state(
    raw: object, *, now: datetime | None = None
) -> EmotionSnapshot:
    """Resolve persisted state after lazy exponential decay toward neutral."""

    if not isinstance(raw, dict) or not raw:
        return neutral_emotion()
    current = as_beijing(now) if now else now_beijing()
    updated_at = _parse_datetime(raw.get("updated_at"))
    age_minutes = (
        max((current - updated_at).total_seconds() / 60.0, 0.0)
        if updated_at is not None
        else EMOTION_PRUNE_AFTER_MINUTES
    )
    if age_minutes >= EMOTION_PRUNE_AFTER_MINUTES:
        return neutral_emotion()
    decay = 0.5 ** (age_minutes / EMOTION_HALF_LIFE_MINUTES)
    try:
        raw_valence = float(raw.get("valence") or 0.0)
        raw_arousal = float(raw.get("arousal") or 0.15)
        raw_intensity = float(raw.get("intensity") or 0.0)
        event_count = int(raw.get("event_count") or 0)
    except (TypeError, ValueError):
        return neutral_emotion()
    valence = _clamp(raw_valence * decay)
    arousal = _clamp(0.15 + (raw_arousal - 0.15) * decay, 0.0, 1.0)
    intensity = _clamp(raw_intensity * decay, 0.0, 1.0)
    raw_label = str(raw.get("label") or "neutral").strip().lower()
    label: EmotionLabel = (
        cast("EmotionLabel", raw_label)
        if raw_label in _LABELS and intensity >= _NEUTRAL_LABEL_THRESHOLD
        else "neutral"
    )
    return EmotionSnapshot(
        label=label,
        valence=valence,
        arousal=arousal,
        intensity=intensity,
        updated_at=updated_at,
        source=str(raw.get("source") or "none")[:32],
        reason=str(raw.get("reason") or "")[:80] if label != "neutral" else "",
        event_count=min(max(event_count, 0), _MAX_EVENT_COUNT),
        age_minutes=age_minutes,
    )


def update_emotion_state(
    raw: object,
    label: EmotionLabel | None,
    *,
    now: datetime,
    actor: int | None = None,
) -> dict[str, Any]:
    """仅确认送达后保存。平静主动收束，不声明则自然衰减，不重新计时。"""

    state = raw if isinstance(raw, dict) else {}
    current = resolve_emotion_state(state, now=now)
    if label == "neutral":
        return {}
    if label is None or label not in _EMOTION_VALUES:
        return state if current.intensity >= _PRUNE_INTENSITY_THRESHOLD else {}
    same_actor = actor == state.get("actor")
    valence, arousal, strength = _EMOTION_VALUES[label]
    # 同一情绪连贯时略微增强。转折时不把上一种情绪的强度加给新情绪。
    previous = current.intensity if same_actor and current.label == label else 0.0
    snapshot = EmotionSnapshot(
        label=label,
        valence=valence,
        arousal=arousal,
        intensity=strength + (1.0 - strength) * previous * 0.7,
        updated_at=now,
        source="dialogue",
        reason=f"上次回复选择了{_LABELS[label]}的语气",
        event_count=current.event_count + 1 if same_actor else 1,
        age_minutes=0.0,
    )
    payload = snapshot.storage_payload()
    if actor is not None:
        payload["actor"] = actor
    return payload


def emotion_public_state(
    raw: object,
    *,
    now: datetime | None = None,
    expressiveness: int = 2,
) -> dict[str, Any]:
    """Return a privacy-safe, human-readable view for Prompt/WebUI/QQ."""

    snapshot = resolve_emotion_state(raw, now=now)
    level = min(max(int(expressiveness), 0), 4)
    expression_scale = (0.20, 0.40, 0.62, 0.82, 1.0)[level]
    expression_intensity = snapshot.intensity * expression_scale
    age_bucket = int(snapshot.age_minutes // 5 * 5) if snapshot.updated_at else 0
    hint = _EXPRESSION_HINTS[snapshot.label]
    if (
        snapshot.label != "neutral"
        and expression_intensity < _VISIBLE_EXPRESSION_THRESHOLD
    ):
        hint = "只剩一点余韵，按平常的语气接话。"
    return {
        "schemaVersion": EMOTION_SCHEMA_VERSION,
        "label": snapshot.label,
        "displayLabel": snapshot.display_label,
        "valence": round(snapshot.valence, 2),
        "arousal": round(snapshot.arousal, 2),
        "intensity": round(snapshot.intensity, 2),
        "expressionIntensity": round(expression_intensity, 2),
        "expressionHint": hint,
        "source": snapshot.source,
        "reason": snapshot.reason,
        "updatedAt": snapshot.updated_at.isoformat() if snapshot.updated_at else None,
        "ageMinutesBucket": age_bucket,
        "eventCount": snapshot.event_count,
    }


def emotion_context_state(
    raw: object,
    *,
    actor: int | None = None,
    now: datetime | None = None,
    expressiveness: int = 2,
) -> dict[str, Any]:
    """只投影这位成员上一次收到的语气，不携带身份或原话。"""

    if isinstance(raw, dict) and raw.get("actor") != actor:
        return {}
    public = emotion_public_state(raw, now=now, expressiveness=expressiveness)
    if public["updatedAt"] is None or (
        public["label"] == "neutral"
        and float(public["expressionIntensity"]) < _NEUTRAL_LABEL_THRESHOLD
    ):
        return {}
    return {
        "label": public["label"],
        "intensity": public["intensity"],
        "expression_intensity": public["expressionIntensity"],
        "expression_hint": public["expressionHint"],
        "source": public["source"],
        "reason": public["reason"],
        "age_minutes_bucket": public["ageMinutesBucket"],
    }


__all__ = [
    "EMOTION_HALF_LIFE_MINUTES",
    "EMOTION_SCHEMA_VERSION",
    "EXPRESSION_CODES",
    "EXPRESSION_INSTRUCTION",
    "EmotionLabel",
    "EmotionSnapshot",
    "emotion_context_state",
    "emotion_public_state",
    "neutral_emotion",
    "resolve_emotion_state",
    "update_emotion_state",
]
