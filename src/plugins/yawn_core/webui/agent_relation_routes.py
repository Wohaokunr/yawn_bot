# ruff: noqa: FAST002, TC001, TID252
"""Agent 群成员关系接口。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from nonebot_plugin_orm import get_session
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from ..data_models.agent_memory import AgentRelation
from ..yawn_agent.context import now_beijing
from ..yawn_agent.memory import normalize_relation_type
from ..yawn_agent.memory_retrieval import opted_out_user_ids
from .agent_route_helpers import (
    check_group_members,
    is_guest_view,
    matching_member_ids,
    member_names,
    visible_relation_clauses,
)
from .config import API_PATH
from .deps import (
    AdminWriteSession,
    RelationViewSession,
    ok,
    page_params,
)
from .hub import hub
from .route_helpers import parse_entity_id, require_group
from .route_models import (
    EntityId,
    RelationBatchBody,
    RelationCreateBody,
    RelationPatchBody,
)
from .service import (
    iso,
    load_relation_graph,
    page_meta,
    serialize_guest_relation,
    serialize_relation,
)

router = APIRouter(prefix=API_PATH)

# 低置信阈值与前端“待复核”口径一致。
LOW_CONFIDENCE_THRESHOLD = 0.4


# 列表可排序字段白名单；id 作为稳定次序兜底，翻页时不跳行。
_RELATION_SORTS: dict[str, Any] = {
    "confidence": AgentRelation.confidence,
    "lastSeen": AgentRelation.last_seen_at,
    "evidence": AgentRelation.evidence_count,
    "type": AgentRelation.relation_type,
}


def _relation_order(sort: str, order: str) -> list[Any]:
    column = _RELATION_SORTS.get(sort, AgentRelation.confidence)
    if order == "asc":
        return [column.asc(), AgentRelation.id.asc()]
    return [column.desc(), AgentRelation.id.desc()]


async def _relation_page_mutual(
    db: Any, group_id: int, endpoints: set[int]
) -> set[tuple[int, int, int, str]]:
    """当前页每条边是否存在同类型反向边（A→B 与 B→A 互相成立）。"""

    if not endpoints:
        return set()
    reverse = (
        await db.execute(
            select(
                AgentRelation.receiver_bot_id,
                AgentRelation.subject_user_id,
                AgentRelation.object_user_id,
                AgentRelation.relation_type,
            ).where(
                AgentRelation.group_id == group_id,
                AgentRelation.subject_user_id.in_(endpoints),
                AgentRelation.object_user_id.in_(endpoints),
            )
        )
    ).all()
    return {
        (receiver, subject, target, kind)
        for receiver, subject, target, kind in reverse
    }


@router.get("/agent/groups/{group_id}/relations")
async def get_relations(  # noqa: PLR0913, PLR0917
    group_id: int,
    _session: RelationViewSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
    search: str = Query(default="", max_length=24),
    relation_type: str = Query(default="", alias="type", max_length=32),
    source: str = Query(default="", max_length=16),
    member: EntityId | None = Query(default=None),
    min_confidence: float | None = Query(
        default=None, alias="minConfidence", ge=0, le=1
    ),
    max_confidence: float | None = Query(
        default=None, alias="maxConfidence", ge=0, le=1
    ),
    sort: str = Query(default="confidence", max_length=16),
    order: str = Query(default="desc", max_length=4),
) -> dict[str, Any]:
    page, page_size = page_params(page, page_size)
    guest = is_guest_view(_session)
    async with get_session() as db:
        await require_group(db, group_id)
        opted_out = await opted_out_user_ids(db, group_id)
        clauses = visible_relation_clauses(group_id, opted_out)
        if relation_type:
            clauses.append(AgentRelation.relation_type == relation_type)
        # 来源属于管理员投影字段，访客视图忽略该过滤以免借此探测来源。
        if source and not guest:
            clauses.append(AgentRelation.source_kind == source)
        if min_confidence is not None:
            clauses.append(AgentRelation.confidence >= min_confidence)
        if max_confidence is not None:
            clauses.append(AgentRelation.confidence <= max_confidence)
        if member is not None:
            clauses.append(
                or_(
                    AgentRelation.subject_user_id == member,
                    AgentRelation.object_user_id == member,
                )
            )
        keyword = search.strip()
        if (target := parse_entity_id(keyword)) is not None:
            clauses.append(
                or_(
                    AgentRelation.subject_user_id == target,
                    AgentRelation.object_user_id == target,
                )
            )
        elif keyword:
            matched = await matching_member_ids(db, group_id, keyword)
            if not matched:
                return ok([], page_meta(page, page_size, 0))
            clauses.append(
                or_(
                    AgentRelation.subject_user_id.in_(matched),
                    AgentRelation.object_user_id.in_(matched),
                )
            )
        total = int(
            await db.scalar(
                select(func.count()).select_from(AgentRelation).where(*clauses)
            )
            or 0
        )
        rows = list(
            (
                await db.execute(
                    select(AgentRelation)
                    .where(*clauses)
                    .order_by(*_relation_order(sort, order))
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
        endpoints = {
            int(user_id)
            for row in rows
            for user_id in (row.subject_user_id, row.object_user_id)
        }
        names = await member_names(db, group_id, endpoints)
        mutual = await _relation_page_mutual(db, group_id, endpoints)
    serializer = serialize_guest_relation if guest else serialize_relation
    data: list[dict[str, Any]] = []
    for row in rows:
        item = serializer(row)
        subject_id = int(row.subject_user_id)
        object_id = int(row.object_user_id)
        item["subjectName"] = names.get(subject_id, str(subject_id))
        item["objectName"] = names.get(object_id, str(object_id))
        item["mutual"] = (
            row.receiver_bot_id,
            object_id,
            subject_id,
            row.relation_type,
        ) in mutual
        data.append(item)
    return ok(data, page_meta(page, page_size, total))


@router.get("/agent/groups/{group_id}/relations/summary")
async def get_relation_summary(
    group_id: int, _session: RelationViewSession
) -> dict[str, Any]:
    """Small aggregate used by the table view without loading the full graph."""

    async with get_session() as db:
        await require_group(db, group_id)
        opted_out = await opted_out_user_ids(db, group_id)
        clauses = visible_relation_clauses(group_id, opted_out)
        edge_count, last_seen_at = (
            await db.execute(
                select(
                    func.count(AgentRelation.id),
                    func.max(AgentRelation.last_seen_at),
                ).where(*clauses)
            )
        ).one()
        endpoint_ids = (
            select(AgentRelation.subject_user_id.label("user_id"))
            .where(*clauses)
            .union_all(
                select(AgentRelation.object_user_id.label("user_id")).where(*clauses)
            )
            .subquery()
        )
        linked_member_count = int(
            await db.scalar(select(func.count(func.distinct(endpoint_ids.c.user_id))))
            or 0
        )
        type_rows = (
            await db.execute(
                select(AgentRelation.relation_type, func.count(AgentRelation.id))
                .where(*clauses)
                .group_by(AgentRelation.relation_type)
                .order_by(
                    func.count(AgentRelation.id).desc(),
                    AgentRelation.relation_type,
                )
            )
        ).all()
        now = now_beijing()
        avg_confidence, fresh_count, stale_count, low_count = (
            await db.execute(
                select(
                    func.avg(AgentRelation.confidence),
                    func.count(AgentRelation.id).filter(
                        AgentRelation.last_seen_at >= now - timedelta(days=7)
                    ),
                    func.count(AgentRelation.id).filter(
                        AgentRelation.last_seen_at < now - timedelta(days=60)
                    ),
                    func.count(AgentRelation.id).filter(
                        AgentRelation.confidence < LOW_CONFIDENCE_THRESHOLD
                    ),
                ).where(*clauses)
            )
        ).one()
        reverse = aliased(AgentRelation)
        mutual_count = int(
            await db.scalar(
                select(func.count(AgentRelation.id)).where(
                    *clauses,
                    exists().where(
                        reverse.group_id == AgentRelation.group_id,
                        reverse.receiver_bot_id == AgentRelation.receiver_bot_id,
                        reverse.subject_user_id == AgentRelation.object_user_id,
                        reverse.object_user_id == AgentRelation.subject_user_id,
                        reverse.relation_type == AgentRelation.relation_type,
                    ),
                )
            )
            or 0
        )
        source_rows = (
            []
            if is_guest_view(_session)
            else (
                await db.execute(
                    select(AgentRelation.source_kind, func.count(AgentRelation.id))
                    .where(*clauses)
                    .group_by(AgentRelation.source_kind)
                    .order_by(func.count(AgentRelation.id).desc())
                )
            ).all()
        )
    result: dict[str, Any] = {
        "edgeCount": int(edge_count or 0),
        "linkedMemberCount": linked_member_count,
        "typeCounts": [
            {"type": str(relation_type), "count": int(count)}
            for relation_type, count in type_rows
        ],
        "lastSeenAt": iso(last_seen_at),
        "avgConfidence": (
            round(float(avg_confidence), 4) if avg_confidence is not None else None
        ),
        "mutualEdgeCount": mutual_count,
        "freshEdgeCount": int(fresh_count or 0),
        "staleEdgeCount": int(stale_count or 0),
        "lowConfidenceCount": int(low_count or 0),
    }
    if not is_guest_view(_session):
        result["sourceCounts"] = [
            {"source": str(source_kind), "count": int(count)}
            for source_kind, count in source_rows
        ]
    return ok(result)


@router.get("/agent/groups/{group_id}/relations/graph")
async def get_relation_graph(
    group_id: int, _session: RelationViewSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        return ok(
            await load_relation_graph(db, group_id, guest=is_guest_view(_session))
        )


@router.get("/agent/groups/{group_id}/relations/types")
async def get_relation_types(
    group_id: int, _session: RelationViewSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        opted_out = await opted_out_user_ids(db, group_id)
        clauses = visible_relation_clauses(group_id, opted_out)
        rows = (
            (
                await db.execute(
                    select(AgentRelation.relation_type)
                    .where(*clauses)
                    .distinct()
                    .order_by(AgentRelation.relation_type)
                )
            )
            .scalars()
            .all()
        )
    return ok([str(row) for row in rows])


def _relation_type(value: str) -> str:
    name = normalize_relation_type(value)
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "关系类型不能为空")
    return name


async def _commit_relations(db: Any) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "目标关系已存在，本次更改未保存"
        ) from None


async def _add_reverse_edges(db: Any, group_id: int, rows: list[AgentRelation]) -> int:
    endpoints = {
        uid for row in rows for uid in (row.subject_user_id, row.object_user_id)
    }
    existing = await _relation_page_mutual(db, group_id, endpoints)
    missing = [
        AgentRelation(
            group_id=group_id,
            receiver_bot_id=row.receiver_bot_id,
            subject_user_id=row.object_user_id,
            object_user_id=row.subject_user_id,
            relation_type=row.relation_type,
            source_kind="manual",
            note=row.note,
            confidence=row.confidence,
        )
        for row in rows
        if (
            row.receiver_bot_id,
            row.object_user_id,
            row.subject_user_id,
            row.relation_type,
        )
        not in existing
    ]
    db.add_all(missing)
    return len(missing)


@router.post("/agent/groups/{group_id}/relations")
async def create_relation(
    group_id: int, body: RelationCreateBody, _session: AdminWriteSession
) -> dict[str, Any]:
    relation_type = _relation_type(body.type)
    if body.subject_user_id == body.object_user_id:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "关系两端不能是同一个人"
        )
    async with get_session() as db:
        group = await require_group(db, group_id)
        await check_group_members(
            db, group, {body.subject_user_id, body.object_user_id}
        )
        row = AgentRelation(
            group_id=group_id,
            receiver_bot_id=0,
            subject_user_id=body.subject_user_id,
            object_user_id=body.object_user_id,
            relation_type=relation_type,
            source_kind="manual",
            note=body.note.strip(),
            confidence=body.confidence,
            evidence_count=1,
            last_seen_at=now_beijing(),
        )
        added = (
            await _add_reverse_edges(db, group_id, [row]) if body.also_reverse else 0
        )
        db.add(row)
        await _commit_relations(db)
        await db.refresh(row)
        result = serialize_relation(row)
    await hub.notify_change("agent_relation", str(row.id), group_id=group_id)
    return ok(result, {"reverseCreated": bool(added)})


async def _require_relation(db: Any, group_id: int, relation_id: int) -> AgentRelation:
    opted_out = await opted_out_user_ids(db, group_id)
    row = await db.scalar(
        select(AgentRelation).where(
            *visible_relation_clauses(group_id, opted_out),
            AgentRelation.id == relation_id,
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "关系不存在")
    return row


@router.put("/agent/groups/{group_id}/relations/{relation_id}")
async def update_relation(
    group_id: int,
    relation_id: int,
    body: RelationPatchBody,
    _session: AdminWriteSession,
) -> dict[str, Any]:
    if not body.model_fields_set:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "没有可更新的字段")
    async with get_session() as db:
        group = await require_group(db, group_id)
        row = await _require_relation(db, group_id, relation_id)
        subject = body.subject_user_id or row.subject_user_id
        kind = _relation_type(body.type) if body.type is not None else row.relation_type
        if subject != row.subject_user_id or kind != row.relation_type:
            members = {row.subject_user_id, row.object_user_id}
            if subject not in members:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "主体须为原关系成员"
                )
            await check_group_members(db, group, members)
            if subject == row.object_user_id:
                row.object_user_id, row.subject_user_id = row.subject_user_id, subject
            row.relation_type = kind
            row.source_kind = "manual"
            row.evidence_count = 1
            row.last_seen_at = now_beijing()
        if "note" in body.model_fields_set:
            row.note = (body.note or "").strip()
        if body.confidence is not None:
            row.confidence = body.confidence
        await _commit_relations(db)
        await db.refresh(row)
        result = serialize_relation(row)
    await hub.notify_change("agent_relation", str(relation_id), group_id=group_id)
    return ok(result)


@router.delete("/agent/groups/{group_id}/relations/{relation_id}")
async def delete_relation(
    group_id: int, relation_id: int, _session: AdminWriteSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        row = await _require_relation(db, group_id, relation_id)
        await db.delete(row)
        await db.commit()
    await hub.notify_change("agent_relation", str(relation_id), group_id=group_id)
    return ok({"deleted": 1})


async def _selected_relations(
    db: Any, group_id: int, ids: list[int]
) -> list[AgentRelation]:
    opted_out = await opted_out_user_ids(db, group_id)
    return list(await db.scalars(
        select(AgentRelation).where(
            *visible_relation_clauses(group_id, opted_out),
            AgentRelation.id.in_(ids),
        )
    ))


@router.post("/agent/groups/{group_id}/relations/batch-reverse")
async def batch_reverse_relations(
    group_id: int, body: RelationBatchBody, _session: AdminWriteSession
) -> dict[str, Any]:
    async with get_session() as db:
        group = await require_group(db, group_id)
        rows = await _selected_relations(db, group_id, body.ids)
        await check_group_members(
            db,
            group,
            {uid for row in rows for uid in (row.subject_user_id, row.object_user_id)},
        )
        created = await _add_reverse_edges(db, group_id, rows)
        await _commit_relations(db)
    if created:
        await hub.notify_change("agent_relation", group_id=group_id)
    return ok({
        "created": created, "existing": len(rows) - created,
        "missing": len(set(body.ids)) - len(rows),
    })


@router.post("/agent/groups/{group_id}/relations/batch-delete")
async def batch_delete_relations(
    group_id: int, body: RelationBatchBody, _session: AdminWriteSession
) -> dict[str, Any]:
    """只删除本群内可见的关系。"""

    async with get_session() as db:
        await require_group(db, group_id)
        rows = await _selected_relations(db, group_id, body.ids)
        deleted_ids = [int(row.id) for row in rows]
        for row in rows:
            await db.delete(row)
        await db.commit()
    for relation_id in deleted_ids:
        await hub.notify_change("agent_relation", str(relation_id), group_id=group_id)
    return ok(
        {
            "deleted": len(deleted_ids),
            "missing": len(set(body.ids)) - len(deleted_ids),
        }
    )
