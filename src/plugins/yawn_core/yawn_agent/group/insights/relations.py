"""关系类型、方向和召回顺序。每条记录只在所属群与接收 Bot 内比较。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.plugins.yawn_core.yawn_agent.memory.hygiene import contains_pii, reject_reason

if TYPE_CHECKING:
    from datetime import datetime

    from src.plugins.yawn_core.data_models.agent_memory import AgentRelation

RelationKey = tuple[int, int, str]

RELATION_TTL_DAYS = 180
RELATION_MENTION_TYPE = "mentions"
MIN_MENTION_RELATION_EVIDENCE = 2
# 关系类型先从枚举选择，避免"朋友/好友/好哥们"拆成多条等价边互相挤占。
RELATION_TYPE_CHOICES: tuple[str, ...] = (
    "好友",
    "死党",
    "情侣",
    "伴侣",
    "亲属",
    "师徒",
    "同事",
    "同学",
    "搭子",
    "对立",
)
# 无方向的关系：A 是 B 的好友等价于 B 是 A 的好友。写入时复用反向边、
# 读取时按无序对去重，避免同一段关系以两条边双倍占用注入名额。
SYMMETRIC_RELATION_TYPES = frozenset(RELATION_TYPE_CHOICES) - {"师徒"}
RELATION_TYPE_GUIDE = (
    f"优先使用{'/'.join(RELATION_TYPE_CHOICES)}。"
    "师徒关系以师父为主体、徒弟为客体，方向不明确时不记录。"
)
# 原生提及是保留类型，别名同样不能通过语义提取写入。
RELATION_TYPE_ALIASES: dict[str, str] = {
    "朋友": "好友",
    "好哥们": "好友",
    "好友关系": "好友",
    "friend": "好友",
    "cp": "情侣",
    "对象": "情侣",
    "恋人": "情侣",
    "男女朋友": "情侣",
    "夫妻": "伴侣",
    "爱人": "伴侣",
    "配偶": "伴侣",
    "家人": "亲属",
    "亲戚": "亲属",
    "师傅": "师徒",
    "师父": "师徒",
    "徒弟": "师徒",
    "工友": "同事",
    "校友": "同学",
    "队友": "搭子",
    "游戏搭子": "搭子",
    "仇人": "对立",
    "死对头": "对立",
    "宿敌": "对立",
    "敌人": "对立",
    "提及": RELATION_MENTION_TYPE,
    "常提及": RELATION_MENTION_TYPE,
    "at": RELATION_MENTION_TYPE,
    "常at": RELATION_MENTION_TYPE,
}
# 注入候选按"最后见到"分段降权：老边让位给近期仍在互动的新边。
_RELATION_RECENCY_WEIGHTS: tuple[tuple[int, float], ...] = (
    (7, 1.0),
    (30, 0.9),
    (90, 0.7),
    (180, 0.5),
)


def normalize_relation_type(raw: object) -> str:
    """归一化关系类型：去空白、映射常见同义词，保留枚举外的简短自定义词。"""

    text = re.sub(r"\s+", "", str(raw or ""))
    if not text or reject_reason(str(raw)) or reject_reason(text) or contains_pii(text):
        return ""
    if text.lower() == RELATION_MENTION_TYPE:
        return RELATION_MENTION_TYPE
    return RELATION_TYPE_ALIASES.get(text.lower(), text)[:32]


def relation_pair_key(
    subject_user_id: int, object_user_id: int, relation_type: str
) -> RelationKey:
    """关系去重键：无方向关系用有序化的无序对，有方向关系保持原向。"""

    subject, target = int(subject_user_id), int(object_user_id)
    if relation_type in SYMMETRIC_RELATION_TYPES and subject > target:
        subject, target = target, subject
    return subject, target, relation_type


def dedupe_symmetric_relations(rows: list[AgentRelation]) -> list[AgentRelation]:
    """按 relation_pair_key 保留首个（调用方应先按优先级排序）。"""

    seen: set[tuple[int, int, int, int, str]] = set()
    kept: list[AgentRelation] = []
    for row in rows:
        key = (
            int(row.group_id or 0),
            int(row.receiver_bot_id or 0),
            *relation_pair_key(
                row.subject_user_id, row.object_user_id, row.relation_type
            ),
        )
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return kept


def effective_relation_confidence(
    confidence: float, last_seen_at: datetime | None, now: datetime
) -> float:
    """注入候选的生效置信度：原始置信度乘以按最后见到时间的分段降权。

    原始置信度随再观察只增不减，若直接排序，沉寂数月的老边会永远霸占
    注入名额；降权在读取侧计算，不回写数据库，避免整理任务的写放大。
    """

    seen_at = last_seen_at or now
    age_days = max(0.0, (now - seen_at).total_seconds() / 86400.0)
    weight = _RELATION_RECENCY_WEIGHTS[-1][1]
    for threshold, factor in _RELATION_RECENCY_WEIGHTS:
        if age_days <= threshold:
            weight = factor
            break
    return max(0.0, min(1.0, float(confidence or 0.0) * weight))


def ranked_relations(
    rows: list[AgentRelation], now: datetime, *, limit: int, min_confidence: float = 0
) -> list[AgentRelation]:
    """群聊与工具共用同一排序，手工和显式记录优先，再看时效与证据。"""
    scores = []
    for row in rows:
        if row.subject_user_id == row.object_user_id or not normalize_relation_type(
            row.relation_type
        ):
            continue
        score = effective_relation_confidence(row.confidence, row.last_seen_at, now)
        if score >= min_confidence or row.source_kind == "manual":
            scores.append((score, row))
    scores.sort(
        key=lambda item: (
            item[1].source_kind != "manual",
            item[1].source_kind != "agent",
            -item[0],
            -int(item[1].evidence_count or 0),
            int(item[1].id or 0),
        )
    )
    return dedupe_symmetric_relations([row for _, row in scores])[:limit]
