# ruff: noqa: FAST002, TC001, TID252
"""Agent 群成员关系接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from nonebot_plugin_orm import get_session
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from ..data_models.agent_memory import AgentRelation
from ..yawn_agent.context.models import now_beijing
from ..yawn_agent.group.insights.relations import (
    RELATION_MENTION_TYPE,
    SYMMETRIC_RELATION_TYPES,
    normalize_relation_type,
)
from ..yawn_agent.group.insights.signals import relation_bot_ids
from ..yawn_agent.group.insights.storage import matching_relations
from ..yawn_agent.memory.hygiene import sanitize_fact
from .agent_route_helpers import (
    GroupVisibility,
    group_visibility,
    is_guest_view,
    matching_member_ids,
    member_names,
)
from .config import API_PATH
from .deps import (
    AdminWriteSession,
    RelationViewSession,
    ok,
    page_params,
)
from .group_insights.graph import load_relation_graph
from .group_insights.records import (
    relation_summary,
    reverse_key,
    reverse_keys,
    serialize_relation,
)
from .hub import hub
from .route_helpers import optimistic_write_lock, parse_entity_id
from .route_models import (
    EntityId,
    RelationBatchBody,
    RelationCreateBody,
    RelationPatchBody,
)
from .service import page_meta

router = APIRouter(prefix=API_PATH)

# 列表可排序字段白名单；id 作为稳定次序兜底，翻页时不跳行。
_RELATION_SORTS: dict[str, Any] = {
    "confidence": AgentRelation.confidence,
    "lastSeen": AgentRelation.last_seen_at,
    "evidence": AgentRelation.evidence_count,
    "type": AgentRelation.relation_type,
}


def _relation_order(sort: str, order: str, *, guest: bool) -> list[Any]:
    if guest and sort == "evidence":
        sort = "confidence"
    column = _RELATION_SORTS.get(sort, AgentRelation.confidence)
    if order == "asc":
        return [column.asc(), AgentRelation.id.asc()]
    return [column.desc(), AgentRelation.id.desc()]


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
        scope = await group_visibility(db, group_id, guest=guest)
        clauses = scope.relations()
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
            matched = matching_member_ids(group_id, keyword)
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
                    .order_by(*_relation_order(sort, order, guest=guest))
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
        mutual = await reverse_keys(db, group_id, rows)
    data: list[dict[str, Any]] = []
    for row in rows:
        item = serialize_relation(row, guest=guest)
        subject_id = int(row.subject_user_id)
        object_id = int(row.object_user_id)
        item["subjectName"] = names.get(subject_id, str(subject_id))
        item["objectName"] = names.get(object_id, str(object_id))
        item["mutual"] = reverse_key(row) in mutual
        data.append(item)
    return ok(data, page_meta(page, page_size, total))


@router.get("/agent/groups/{group_id}/relations/summary")
async def get_relation_summary(
    group_id: int, _session: RelationViewSession
) -> dict[str, Any]:
    async with get_session() as db:
        scope = await group_visibility(db, group_id, guest=is_guest_view(_session))
        return ok(await relation_summary(db, scope))


@router.get("/agent/groups/{group_id}/relations/graph")
async def get_relation_graph(
    group_id: int, _session: RelationViewSession
) -> dict[str, Any]:
    async with get_session() as db:
        return ok(
            await load_relation_graph(db, group_id, guest=is_guest_view(_session))
        )


@router.get("/agent/groups/{group_id}/relations/types")
async def get_relation_types(
    group_id: int, _session: RelationViewSession
) -> dict[str, Any]:
    async with get_session() as db:
        scope = await group_visibility(db, group_id, guest=is_guest_view(_session))
        clauses = scope.relations()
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
    if not name or name == RELATION_MENTION_TYPE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "请输入可公开的成员关系，提及由消息记录自动统计",
        )
    return name


def _relation_note(value: str | None) -> str:
    if not value or not value.strip():
        return ""
    note = sanitize_fact(value)
    if not note:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "请填写可公开且不含指令的关系备注"
        )
    return note


def _check_relation_members(scope: GroupVisibility, members: set[int]) -> int:
    if not members:
        return 0
    if members & scope.opted_out:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "不可关联已隐私退出的成员"
        )
    if scope.telegram:
        if scope.receiver is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "当前 Telegram 群没有可用的接收 Bot"
            )
        if not members <= scope.members:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "只可关联本群已允许记忆的成员"
            )
    elif min(members) <= 0:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "QQ 成员标识必须为正整数"
        )
    receiver_id = scope.receiver.bot_id if scope.receiver else 0
    if members & relation_bot_ids(receiver_id):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Bot 来往请在 Bot 关系中维护"
        )
    return receiver_id


async def _check_symmetric_pair(
    db: Any,
    row: AgentRelation,
    kind: str,
) -> None:
    # 老版本可能以任一方向保存。保留原始记录，不再创建镜像。
    if kind not in SYMMETRIC_RELATION_TYPES:
        return
    key = (row.subject_user_id, row.object_user_id, kind)
    existing = await db.scalar(
        matching_relations(row.group_id, row.receiver_bot_id, [key]).where(
            AgentRelation.id != row.id
        )
    )
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "这两人已有相同的无方向关系")


async def _commit_relations(db: Any) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "目标关系已存在，本次更改未保存"
        ) from None


async def _add_reverse_edges(db: Any, group_id: int, rows: list[AgentRelation]) -> int:
    rows = [
        row
        for row in rows
        if row.relation_type not in SYMMETRIC_RELATION_TYPES
        and row.relation_type != RELATION_MENTION_TYPE
    ]
    existing = await reverse_keys(db, group_id, rows)
    missing = [
        AgentRelation(
            group_id=group_id,
            receiver_bot_id=row.receiver_bot_id,
            subject_user_id=row.object_user_id,
            object_user_id=row.subject_user_id,
            relation_type=row.relation_type,
            source_kind="manual",
            note=_relation_note(row.note),
            confidence=row.confidence,
        )
        for row in rows
        if reverse_key(row) not in existing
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
    async with optimistic_write_lock, get_session() as db:
        scope = await group_visibility(db, group_id)
        receiver_id = _check_relation_members(
            scope, {body.subject_user_id, body.object_user_id}
        )
        row = AgentRelation(
            group_id=group_id,
            receiver_bot_id=receiver_id,
            subject_user_id=body.subject_user_id,
            object_user_id=body.object_user_id,
            relation_type=relation_type,
            source_kind="manual",
            note=_relation_note(body.note),
            confidence=body.confidence,
            evidence_count=1,
            last_seen_at=now_beijing(),
        )
        await _check_symmetric_pair(db, row, relation_type)
        added = (
            await _add_reverse_edges(db, group_id, [row]) if body.also_reverse else 0
        )
        db.add(row)
        await _commit_relations(db)
        await db.refresh(row)
        result = serialize_relation(row)
    await hub.notify_change("agent_relation", str(row.id), group_id=group_id)
    return ok(result, {"reverseCreated": bool(added)})


async def _require_relation(
    db: Any, scope: GroupVisibility, relation_id: int
) -> AgentRelation:
    row = await db.scalar(
        select(AgentRelation).where(
            *scope.relations(),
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
    async with optimistic_write_lock, get_session() as db:
        scope = await group_visibility(db, group_id)
        row = await _require_relation(db, scope, relation_id)
        subject = body.subject_user_id or row.subject_user_id
        kind = row.relation_type
        if body.type is not None and body.type != kind:
            kind = _relation_type(body.type)
        if subject != row.subject_user_id or kind != row.relation_type:
            members = {row.subject_user_id, row.object_user_id}
            if subject not in members:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "主体须为原关系成员"
                )
            _check_relation_members(scope, members)
            if kind == RELATION_MENTION_TYPE:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "不能反转提及记录"
                )
            await _check_symmetric_pair(db, row, kind)
            if subject == row.object_user_id:
                row.object_user_id, row.subject_user_id = row.subject_user_id, subject
            row.relation_type = kind
            row.source_kind = "manual"
            row.evidence_count = 1
            row.last_seen_at = now_beijing()
        note = (
            _relation_note(body.note) if "note" in body.model_fields_set else row.note
        )
        confidence = row.confidence if body.confidence is None else body.confidence
        if (note, confidence) != (row.note, row.confidence):
            row.note, row.confidence = note, confidence
            row.source_kind = "manual"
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
        scope = await group_visibility(db, group_id)
        row = await _require_relation(db, scope, relation_id)
        await db.delete(row)
        await db.commit()
    await hub.notify_change("agent_relation", str(relation_id), group_id=group_id)
    return ok({"deleted": 1})


async def _selected_relations(
    db: Any, scope: GroupVisibility, ids: list[int]
) -> list[AgentRelation]:
    return list(
        await db.scalars(
            select(AgentRelation).where(
                *scope.relations(),
                AgentRelation.id.in_(ids),
            )
        )
    )


@router.post("/agent/groups/{group_id}/relations/batch-reverse")
async def batch_reverse_relations(
    group_id: int, body: RelationBatchBody, _session: AdminWriteSession
) -> dict[str, Any]:
    async with optimistic_write_lock, get_session() as db:
        scope = await group_visibility(db, group_id)
        rows = await _selected_relations(db, scope, body.ids)
        _check_relation_members(
            scope,
            {uid for row in rows for uid in (row.subject_user_id, row.object_user_id)},
        )
        created = await _add_reverse_edges(db, group_id, rows)
        await _commit_relations(db)
    if created:
        await hub.notify_change("agent_relation", group_id=group_id)
    return ok(
        {
            "created": created,
            "existing": len(rows) - created,
            "missing": len(set(body.ids)) - len(rows),
        }
    )


@router.post("/agent/groups/{group_id}/relations/batch-delete")
async def batch_delete_relations(
    group_id: int, body: RelationBatchBody, _session: AdminWriteSession
) -> dict[str, Any]:
    """只删除本群内可见的关系。"""

    async with get_session() as db:
        scope = await group_visibility(db, group_id)
        rows = await _selected_relations(db, scope, body.ids)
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
