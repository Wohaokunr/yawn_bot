"""列表、导出、汇总与图谱共用的记录投影。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, func, or_, select, tuple_
from sqlalchemy.orm import aliased

from src.plugins.yawn_core.data_models.agent_memory import AgentRelation
from src.plugins.yawn_core.webui.service import iso
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.group.insights.relations import (
    RELATION_MENTION_TYPE,
    SYMMETRIC_RELATION_TYPES,
)
from src.plugins.yawn_core.yawn_agent.memory.hygiene import sanitize_fact

if TYPE_CHECKING:
    from src.plugins.yawn_core.webui.agent_route_helpers import GroupVisibility

RELATION_GRAPH_LIMIT = 5000
LOW_CONFIDENCE_THRESHOLD = 0.4


def serialize_relation(row: AgentRelation, *, guest: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": str(row.id),
        "subjectUserId": str(row.subject_user_id),
        "objectUserId": str(row.object_user_id),
        "type": row.relation_type,
        "note": sanitize_fact(row.note) or "",
        "confidence": row.confidence,
        "lastSeenAt": iso(row.last_seen_at),
    }
    if not guest:
        data.update(
            groupId=str(row.group_id),
            sourceKind=row.source_kind,
            evidenceCount=row.evidence_count,
        )
    return data


def recent_relations(scope: GroupVisibility) -> Any:
    """两种导出和图谱按同样的稳定顺序截取最近记录。"""
    return (
        select(AgentRelation)
        .where(*scope.relations())
        .order_by(AgentRelation.last_seen_at.desc(), AgentRelation.id.desc())
    )


def reverse_key(row: AgentRelation) -> tuple[int, int, int, str]:
    return (
        row.receiver_bot_id,
        row.object_user_id,
        row.subject_user_id,
        row.relation_type,
    )


def graph_edges(rows: list[AgentRelation], *, guest: bool) -> list[dict[str, Any]]:
    """仅关联两端均可见、接收 Bot 相同的有向记录，不向客户端暴露接收方标识。"""
    reverse = {
        reverse_key(row): str(row.id)
        for row in rows
        if row.relation_type not in SYMMETRIC_RELATION_TYPES
    }
    result = []
    for row in rows:
        item = serialize_relation(row, guest=guest)
        if row.relation_type not in SYMMETRIC_RELATION_TYPES:
            item["reverseId"] = reverse.get(
                (
                    row.receiver_bot_id,
                    row.subject_user_id,
                    row.object_user_id,
                    row.relation_type,
                )
            )
        result.append(item)
    return result


async def reverse_keys(
    db: Any,
    group_id: int,
    rows: list[AgentRelation],
) -> set[tuple[int, int, int, str]]:
    """仅在同群、同接收 Bot 下查找本页可见记录的反向键。"""
    if not rows:
        return set()
    columns = (
        AgentRelation.receiver_bot_id,
        AgentRelation.subject_user_id,
        AgentRelation.object_user_id,
        AgentRelation.relation_type,
    )
    result = await db.execute(
        select(*columns).where(
            AgentRelation.group_id == group_id,
            tuple_(*columns).in_({reverse_key(row) for row in rows}),
        )
    )
    return {(bot, source, target, kind) for bot, source, target, kind in result.all()}


async def relation_summary(db: Any, scope: GroupVisibility) -> dict[str, Any]:
    """原始记录用于治理，只有提及记录用于计算双向提及率。"""
    clauses = scope.relations()
    now = now_beijing()
    seen = AgentRelation.last_seen_at
    stale = seen <= now - timedelta(days=60)
    low = AgentRelation.confidence < LOW_CONFIDENCE_THRESHOLD
    mention = AgentRelation.relation_type == RELATION_MENTION_TYPE
    reverse = aliased(AgentRelation)
    mutual = exists().where(
        reverse.group_id == AgentRelation.group_id,
        reverse.receiver_bot_id == AgentRelation.receiver_bot_id,
        reverse.subject_user_id == AgentRelation.object_user_id,
        reverse.object_user_id == AgentRelation.subject_user_id,
        reverse.relation_type == AgentRelation.relation_type,
    )
    count = func.count(AgentRelation.id)
    summary = (
        await db.execute(
            select(
                count.label("edges"),
                func.max(seen).label("last_seen"),
                func.avg(AgentRelation.confidence).label("confidence"),
                count.filter(seen > now - timedelta(days=7)).label("fresh"),
                count.filter(stale).label("stale"),
                count.filter(low).label("low"),
                count.filter(or_(low, stale)).label("review"),
                count.filter(mutual).label("mutual"),
                count.filter(mention).label("mentions"),
                count.filter(mention, mutual).label("mutual_mentions"),
            ).where(*clauses)
        )
    ).one()
    endpoints = (
        select(AgentRelation.subject_user_id)
        .where(*clauses)
        .union(select(AgentRelation.object_user_id).where(*clauses))
        .subquery()
    )
    linked = await db.scalar(select(func.count()).select_from(endpoints))
    types = await db.execute(
        select(AgentRelation.relation_type, count)
        .where(*clauses)
        .group_by(AgentRelation.relation_type)
        .order_by(count.desc(), AgentRelation.relation_type)
    )
    result = {
        "edgeCount": summary.edges,
        "linkedMemberCount": linked,
        "typeCounts": [{"type": kind, "count": n} for kind, n in types],
        "lastSeenAt": iso(summary.last_seen),
        "avgConfidence": round(summary.confidence, 4)
        if summary.confidence is not None
        else None,
        "mutualEdgeCount": summary.mutual,
        "mentionEdgeCount": summary.mentions,
        "mutualMentionCount": summary.mutual_mentions,
        "freshEdgeCount": summary.fresh,
        "staleEdgeCount": summary.stale,
        "lowConfidenceCount": summary.low,
        "reviewCount": summary.review,
    }
    if not scope.guest:
        sources = await db.execute(
            select(AgentRelation.source_kind, count)
            .where(*clauses)
            .group_by(AgentRelation.source_kind)
            .order_by(count.desc(), AgentRelation.source_kind)
        )
        result["sourceCounts"] = [{"source": kind, "count": n} for kind, n in sources]
    return result
