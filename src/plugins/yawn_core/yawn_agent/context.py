# ruff: noqa: E501, PLR0912, PLR0913, C901, ARG001, RUF046
"""群聊 Agent 上下文和活跃度计算。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from .topic_state import build_topic_state

if TYPE_CHECKING:
    from collections.abc import Sequence

_CST = timezone(timedelta(hours=8))
_MESSAGE_CHAR_LIMIT = 800
_MESSAGE_CONTEXT_CHAR_BUDGET = 6_000
_TOPIC_BREAK_MINUTES = 30


def as_beijing(moment: datetime) -> datetime:
    """Convert an aware timestamp to Beijing wall time; naive values already use it."""
    return moment.astimezone(_CST).replace(tzinfo=None) if moment.tzinfo else moment


def now_beijing() -> datetime:
    """北京时间 naive；与 yawn_core 其余模块的时间约定保持一致。"""

    return datetime.now(_CST).replace(tzinfo=None)


@dataclass(frozen=True, slots=True)
class ActivitySnapshot:
    last_message_at: datetime | None
    messages_5m: int = 0
    messages_20m: int = 0
    messages_60m: int = 0
    participants_60m: int = 0
    replies_60m: int = 0
    mentions_60m: int = 0
    last_agent_at: datetime | None = None
    # 主动发言专用冷却基准；与被动回复刷新的 last_agent_at 解耦。
    last_proactive_at: datetime | None = None
    proactive_today: int = 0
    # bot 发言落库后，"群里有人说话"要区分真人与 bot 自言。
    last_member_message_at: datetime | None = None
    member_messages_60m: int = 0
    member_messages_5m: int = 0
    member_participants_5m: int = 0
    # 冷场暖场事实（idle_warmup.WarmupState）；None 表示调用方未提供，
    # 暖场退回只看 last_message_at 的旧口径（仅测试/旧调用）。
    warmup: Any = None


@dataclass(frozen=True, slots=True)
class CurrentTurn:
    """当前触发回合的结构化事实；普通对话与调试回放共用。"""

    message_id: int | None
    user_id: int
    name: str
    role: str
    title: str | None
    content: str
    mentions: tuple[int, ...] = ()
    reply_to: dict[str, Any] | None = None
    trigger: str = "debug_replay"
    received_at: str | None = None
    media_types: tuple[str, ...] = ()
    media: tuple[dict[str, Any], ...] = ()
    forward_nodes: int = 0
    truncated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def prompt_dict(self) -> dict[str, Any]:
        """Sparse prompt representation; omit defaults that carry no meaning."""

        payload: dict[str, Any] = {
            "user_id": self.user_id,
            "name": self.name,
            "content": self.content,
            "trigger": self.trigger,
        }
        if self.message_id is not None:
            payload["message_id"] = self.message_id
        if self.role and self.role != "member":
            payload["role"] = self.role
        if self.title:
            payload["title"] = self.title
        if self.mentions:
            payload["mentions"] = list(self.mentions)
        if self.reply_to:
            payload["reply_to"] = self.reply_to
        if self.received_at:
            payload["received_at"] = self.received_at
        if self.media_types:
            payload["media_types"] = list(self.media_types)
        if self.media:
            payload["media"] = list(self.media)
        if self.forward_nodes:
            payload["forward_nodes"] = self.forward_nodes
        if self.truncated:
            payload["truncated"] = True
        return payload


def turn_prompt_payload(current_turn: CurrentTurn | dict[str, Any] | None) -> dict[str, Any]:
    if current_turn is None:
        return {}
    if isinstance(current_turn, dict):
        return dict(current_turn)
    prompt_dict = getattr(current_turn, "prompt_dict", None)
    if callable(prompt_dict):
        value = prompt_dict()
        return dict(value) if isinstance(value, dict) else {}
    return {}


def build_current_turn(
    *,
    message_id: int | None,
    user_id: int,
    name: str | None,
    role: str | None,
    title: str | None,
    content: str,
    mentions: Sequence[int] = (),
    reply_chain: Sequence[dict[str, Any]] = (),
    trigger: str,
    received_at: datetime | None,
    media_refs: Sequence[dict[str, Any]] = (),
    forward_nodes: int = 0,
    truncated: bool = False,
) -> CurrentTurn:
    """从实时消息或数据库行构建同一种当前回合结构。"""

    if received_at is not None and received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=_CST)
    reply_to: dict[str, Any] | None = None
    if reply_chain:
        raw = reply_chain[0]
        reply_to = {
            "message_id": raw.get("message_id"),
            "user_id": raw.get("user_id"),
            "name": str(raw.get("nickname") or "未知用户")[:64],
            "text": str(raw.get("text") or "")[:720],
        }
    clean_mentions: list[int] = []
    for raw_user_id in mentions:
        try:
            mention_user_id = int(raw_user_id)
        except (TypeError, ValueError):
            continue
        if mention_user_id > 0 and mention_user_id not in clean_mentions:
            clean_mentions.append(mention_user_id)
    clean_media: list[dict[str, Any]] = []
    for item in media_refs[:20]:
        if not isinstance(item, dict):
            continue
        media_type = str(item.get("type") or "media")[:24]
        source = str(item.get("source") or "current")[:16]
        summary: dict[str, Any] = {"type": media_type, "source": source}
        if item.get("name"):
            summary["name"] = str(item.get("name"))[:120]
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size > 0:
            summary["size_bytes"] = size
        for field in ("source_message_id", "source_user_id"):
            try:
                value = int(item.get(field) or 0)
            except (TypeError, ValueError):
                value = 0
            if value:
                summary[field] = value
        clean_media.append(summary)
    return CurrentTurn(
        message_id=message_id,
        user_id=int(user_id),
        name=(name or str(user_id))[:64],
        role=(role or "member")[:16],
        title=(title or "")[:64] or None,
        content=content,
        mentions=tuple(clean_mentions),
        reply_to=reply_to,
        trigger=trigger,
        received_at=received_at.isoformat() if received_at else None,
        media_types=tuple(
            str(item.get("type") or "media")[:24]
            for item in media_refs[:20]
            if isinstance(item, dict)
        ),
        media=tuple(clean_media),
        forward_nodes=max(int(forward_nodes), 0),
        truncated=bool(truncated),
    )


def topic_break_before(previous: datetime | None, current: datetime) -> bool:
    """相邻消息相隔 30 分钟即标记为旧话题边界。"""

    return bool(
        previous
        and current - previous >= timedelta(minutes=_TOPIC_BREAK_MINUTES)
    )


def coldness_score(snapshot: ActivitySnapshot, now: datetime) -> float:
    if snapshot.last_message_at is None:
        return 1.0
    idle = max((now - snapshot.last_message_at).total_seconds() / 1800.0, 0.0)
    activity = min(snapshot.messages_5m / 5, 1.0) * 0.4
    activity += min(snapshot.messages_20m / 20, 1.0) * 0.3
    activity += min(snapshot.participants_60m / 8, 1.0) * 0.2
    interaction = min((snapshot.replies_60m + snapshot.mentions_60m) / 8, 1.0) * 0.1
    return max(0.0, min(1.0, idle / 2.0 + 0.35 - activity - interaction))


def is_recent(
    timestamp: datetime | None, now: datetime, minutes: float
) -> bool:
    """timestamp 是否落在 now 往前 minutes 分钟内；None 视为很久以前。"""

    return bool(
        timestamp and now - timestamp < timedelta(minutes=max(minutes, 0))
    )


def is_cooldown_active(
    snapshot: ActivitySnapshot, now: datetime, cooldown_minutes: int
) -> bool:
    return is_recent(snapshot.last_agent_at, now, cooldown_minutes)


def trim_context_messages(
    messages: list[dict[str, Any]],
    *,
    max_messages: int = 40,
    max_message_chars: int = _MESSAGE_CHAR_LIMIT,
    char_budget: int = _MESSAGE_CONTEXT_CHAR_BUDGET,
) -> list[dict[str, Any]]:
    """从最新消息向前保留有界历史，并截断单条超长文本。"""

    if max_messages <= 0 or max_message_chars <= 0 or char_budget <= 0:
        return []
    kept: list[dict[str, Any]] = []
    remaining = max(int(char_budget), 0)
    for item in reversed(messages[-max(int(max_messages), 0) :]):
        if remaining <= 0:
            break
        text = str(item.get("text") or "")
        bounded = text[: min(max(int(max_message_chars), 0), remaining)]
        kept.append({**item, "text": bounded})
        remaining -= len(bounded)
    kept.reverse()
    return kept


def build_context(
    *,
    group_id: int,
    group_name: str | None,
    messages: list[dict[str, Any]],
    members: list[dict[str, Any]],
    memories: list[dict[str, Any]],
    relations: list[str],
    activity: ActivitySnapshot,
    bot_bonds: list[dict[str, Any]] | None = None,
    persona: dict[str, Any] | str | None = None,
    active_topic: str | None = None,
    emotion_state: dict[str, Any] | None = None,
    reference_at: datetime | None = None,
) -> dict[str, Any]:
    # Persona belongs to the stable prompt prefix.  Keeping it out of the
    # dynamic JSON prevents a group message from invalidating the cacheable
    # prefix and avoids sending the same policy twice.
    now = (reference_at or now_beijing()).replace(second=0, microsecond=0)
    coldness = coldness_score(activity, now)
    stable_members = sorted(
        [
            {
                "user_id": item.get("user_id"),
                "name": item.get("name"),
                **(
                    {"role": item.get("role")}
                    if item.get("role") and item.get("role") != "member"
                    else {}
                ),
                **({"title": item.get("title")} if item.get("title") else {}),
            }
            for item in members[:100]
        ],
        key=lambda item: (int(item.get("user_id") or 0), str(item.get("name") or "")),
    )
    # core（反复确认的稳定事实）不参与 salience 竞争，始终排在最前；
    # 其余按显著度排序，保证同数据下顺序确定。
    stable_memories = sorted(
        memories[:30],
        key=lambda item: (
            0 if str(item.get("type") or "") == "core" else 1,
            -float(item.get("salience") or 0),
            str(item.get("type") or ""),
            str(item.get("key") or ""),
        ),
    )
    prompt_memories = [
        {
            key: item.get(key)
            for key in (
                "type",
                "subject_user_id",
                "subject_name",
                "key",
                "content",
                "source_scope",
                "self_told",
            )
            if item.get(key) not in (None, "", [], {})
        }
        for item in stable_memories
    ]
    # 关系边由调用方渲染成可读文本行（如"小张(1) —情侣→ 小李(2)：官宣过"），
    # 顺序即注入优先级；关系随每次请求变化，属于易变层而非稳定层。
    relation_lines = list(relations[:50])
    clean_emotion = {
        str(key): value
        for key, value in (emotion_state or {}).items()
        if key not in {"updated_at", "last_prefix"}
    }
    trimmed_messages = trim_context_messages(messages)
    topic_state = build_topic_state(active_topic, trimmed_messages)
    return {
        "group_id": group_id,
        "group_name": group_name or "未知群聊",
        # active_topic is kept as a compatibility label for existing callers;
        # topic_state is the authoritative prompt representation from P7.
        "active_topic": active_topic,
        "topic_state": topic_state.prompt_dict(),
        "emotion_state": clean_emotion,
        "activity": {
            # A coarse bucket keeps the value useful without changing every
            # request solely because wall-clock seconds advanced.
            "coldness_bucket": int(round(coldness * 10)),
            "messages_5m": activity.messages_5m,
            "member_messages_5m": activity.member_messages_5m,
            "member_participants_5m": activity.member_participants_5m,
            "messages_20m": activity.messages_20m,
            "participants_60m": activity.participants_60m,
            "replies_60m": activity.replies_60m,
            "mentions_60m": activity.mentions_60m,
        },
        "members": stable_members,
        "messages": trimmed_messages,
        "memories": prompt_memories,
        "relations": relation_lines,
        # Bot 自己与当前发言人/相关成员的关系（见 bot_bond.py）；空时不写，
        # 保持旧上下文形状与 token 不变。
        **({"bot_bonds": list(bot_bonds[:6])} if bot_bonds else {}),
    }


__all__ = [
    "ActivitySnapshot",
    "CurrentTurn",
    "build_context",
    "build_current_turn",
    "coldness_score",
    "is_cooldown_active",
    "is_recent",
    "now_beijing",
    "topic_break_before",
    "trim_context_messages",
    "turn_prompt_payload",
]
