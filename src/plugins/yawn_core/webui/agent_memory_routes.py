# ruff: noqa: FAST002, PLR0913, PLR0917, TC001, TID252
"""Agent 群记忆和成员画像接口。"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from nonebot import logger
from nonebot_plugin_orm import get_session
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError

from ..data_models.agent_memory import AgentMemory, AgentRelation
from ..data_models.bot_user import BotUser
from ..data_models.user_group import UserGroup
from ..yawn_agent.bot_bond import BOND_MEMORY_TYPE
from ..yawn_agent.context import now_beijing
from ..yawn_agent.group_memory_scope import SCOPED_GROUP_VISIBILITY
from ..yawn_agent.memory import (
    compact_group_memory_backlog,
    delete_group_memories,
    delete_member_memories,
    is_memory_compacting,
    rebuild_group_memories,
    record_memory_failure,
)
from ..yawn_agent.memory_hygiene import looks_like_instruction
from .agent_route_helpers import (
    check_group_members,
    group_visibility,
    is_guest_view,
)
from .config import API_PATH
from .deps import AdminReadSession, AdminWriteSession, GroupViewSession, ok, page_params
from .hub import hub
from .route_helpers import (
    check_version,
    optimistic_write_lock,
    require_group,
    search_clause,
)
from .route_models import (
    EntityId,
    MemoryCreateBody,
    MemoryPatchBody,
)
from .service import (
    RELATION_GRAPH_LIMIT,
    agent_memory_status,
    delete_one_memory,
    iso,
    load_visible_memory,
    memory_version,
    page_meta,
    serialize_guest_memory,
    serialize_memory,
    serialize_relation,
)

router = APIRouter(prefix=API_PATH)
_compact_inflight: set[int] = set()
_REBUILD_MAX_BATCHES = 20


def _reject_instruction_content(content: str) -> None:
    """记忆会进入 Agent Prompt；像指令的内容应写进人设而不是记忆。"""

    if looks_like_instruction(content):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "记忆内容看起来是给机器人的指令，请改到人设配置中",
        )


_bg_tasks: set[asyncio.Task[Any]] = set()


@router.get("/agent/groups/{group_id}/memories")
async def get_memories(
    group_id: int,
    _session: GroupViewSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
    search: str = Query(default="", max_length=120),
    memory_type: str = Query(default="", alias="type", max_length=24),
    subject_user_id: EntityId | None = Query(default=None, alias="subjectUserId"),
    *,
    portrait_only: Annotated[bool, Query(alias="portraitOnly")] = False,
    platform_filter: Annotated[
        Literal["qq", "telegram"] | None, Query(alias="platform")
    ] = None,
) -> dict[str, Any]:
    guest_view = is_guest_view(_session)
    if guest_view and platform_filter is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "访客视图不支持平台筛选。")
    page, page_size = page_params(page, page_size)
    clauses: list[Any] = []
    if search:
        pattern = f"%{search}%"
        clauses.append(
            or_(
                AgentMemory.memory_key.ilike(pattern),
                AgentMemory.content.ilike(pattern),
            )
        )
    if guest_view:
        # 访客的 Bot 关系限于阶段和标签，不能从通用记忆列表绕过详情权限。
        clauses.append(AgentMemory.memory_type != BOND_MEMORY_TYPE)
    if portrait_only:
        clauses.append(AgentMemory.memory_type.in_(_SUBJECT_MEMORY_TYPES))
    if memory_type:
        clauses.append(AgentMemory.memory_type == memory_type)
    if subject_user_id is not None:
        clauses.append(AgentMemory.subject_user_id == subject_user_id)
    async with get_session() as db:
        platform = (await require_group(db, group_id)).platform
        if platform_filter is not None and platform != platform_filter:
            return ok([], {**page_meta(page, page_size, 0), "platform": platform})
        scope = await group_visibility(db, group_id, guest=guest_view)
        clauses.extend(scope.memories())
        total = int(
            await db.scalar(
                select(func.count()).select_from(AgentMemory).where(*clauses)
            )
            or 0
        )
        rows = list(
            (
                await db.execute(
                    select(AgentMemory)
                    .where(*clauses)
                    .order_by(AgentMemory.updated_at.desc(), AgentMemory.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
    serializer = serialize_guest_memory if guest_view else serialize_memory
    paging: dict[str, Any] = {**page_meta(page, page_size, total)}
    if not guest_view:
        paging["platform"] = platform
    return ok([serializer(row) for row in rows], paging)


_SUBJECT_MEMORY_TYPES = ("profile", "core", "manual")


@router.get("/agent/groups/{group_id}/memories/subjects")
async def get_memory_subjects(
    group_id: int,
    _session: GroupViewSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
    search: str = Query(default="", max_length=120),
    subject: int | None = Query(default=None, alias="subjectUserId"),
) -> dict[str, Any]:
    page, page_size = page_params(page, page_size)
    async with get_session() as db:
        await require_group(db, group_id)
        scope = await group_visibility(db, group_id, guest=is_guest_view(_session))
        # 过滤和按成员聚合都必须早于分页。
        latest = func.max(AgentMemory.updated_at)
        statement = (
            select(
                AgentMemory.subject_user_id,
                BotUser.nickname,
                UserGroup.group_nickname,
                latest,
                *(
                    func.count(case((AgentMemory.memory_type == kind, 1)))
                    for kind in _SUBJECT_MEMORY_TYPES
                ),
            )
            .select_from(AgentMemory)
            .outerjoin(
                UserGroup,
                (UserGroup.group_id == group_id)
                & (UserGroup.user_id == AgentMemory.subject_user_id),
            )
            .outerjoin(BotUser, BotUser.user_id == UserGroup.user_id)
            .where(
                *scope.memories(),
                AgentMemory.subject_user_id != 0,
                AgentMemory.memory_type.in_(_SUBJECT_MEMORY_TYPES),
            )
            .group_by(
                AgentMemory.subject_user_id, BotUser.nickname, UserGroup.group_nickname
            )
        )
        if subject is not None:
            statement = statement.where(AgentMemory.subject_user_id == subject)
        clause = search_clause(
            search,
            UserGroup.group_nickname,
            BotUser.nickname,
            AgentMemory.subject_user_id,
        )
        if clause is not None:
            statement = statement.where(clause)
        total = await db.scalar(select(func.count()).select_from(statement.subquery()))
        rows = await db.execute(
            statement.order_by(latest.desc(), func.max(AgentMemory.id).desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return ok(
            [
                {
                    "userId": str(user_id),
                    "nickname": nickname or "",
                    "groupNickname": group_nickname,
                    "counts": dict(zip(_SUBJECT_MEMORY_TYPES, counts, strict=True)),
                    "total": sum(counts),
                    "updatedAt": iso(updated_at),
                }
                for user_id, nickname, group_nickname, updated_at, *counts in rows
            ],
            page_meta(page, page_size, int(total or 0)),
        )


@router.get("/agent/groups/{group_id}/memories/export")
async def export_memories(group_id: int, _session: AdminReadSession) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        scope = await group_visibility(db, group_id)
        rows = list(
            (
                await db.execute(
                    select(AgentMemory)
                    .where(*scope.memories())
                    .order_by(AgentMemory.id)
                    .limit(RELATION_GRAPH_LIMIT)
                )
            )
            .scalars()
            .all()
        )
        relation_rows = list(
            (
                await db.execute(
                    select(AgentRelation)
                    .where(*scope.relations())
                    .order_by(AgentRelation.id)
                    .limit(RELATION_GRAPH_LIMIT)
                )
            )
            .scalars()
            .all()
        )
    return ok(
        {
            "groupId": str(group_id),
            "memories": [serialize_memory(row) for row in rows],
            "relations": [serialize_relation(row) for row in relation_rows],
        }
    )


@router.get("/agent/groups/{group_id}/memories/status")
async def get_memory_status(
    group_id: int, _session: AdminReadSession
) -> dict[str, Any]:
    async with get_session() as db:
        group = await require_group(db, group_id)
        return ok(await agent_memory_status(db, group_id, platform=group.platform))


async def _run_manual_compact(group_id: int) -> None:
    try:
        async with get_session() as db:
            await compact_group_memory_backlog(db, group_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("WebUI 手动记忆整理失败: %s", group_id)
        try:
            async with get_session() as db:
                await record_memory_failure(
                    db, group_id, f"手动整理异常: {type(exc).__name__}"
                )
        except Exception:  # noqa: BLE001
            logger.exception("WebUI 手动记忆失败状态写入失败: %s", group_id)
    finally:
        _compact_inflight.discard(group_id)
        await hub.notify_change("agent_memory", str(group_id), group_id=group_id)


async def _run_manual_rebuild(group_id: int) -> None:
    try:
        async with get_session() as db:
            await rebuild_group_memories(db, group_id)
        async with get_session() as db:
            # 重建会把全部存量原文重新入队，手动触发时多推进一些批次。
            await compact_group_memory_backlog(
                db, group_id, max_batches=_REBUILD_MAX_BATCHES
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("WebUI 手动记忆重建失败: %s", group_id)
        try:
            async with get_session() as db:
                await record_memory_failure(
                    db, group_id, f"手动重建异常: {type(exc).__name__}"
                )
        except Exception:  # noqa: BLE001
            logger.exception("WebUI 手动重建失败状态写入失败: %s", group_id)
    finally:
        _compact_inflight.discard(group_id)
        await hub.notify_change("agent_memory", str(group_id), group_id=group_id)


@router.post("/agent/groups/{group_id}/memories/compact")
async def trigger_memory_compact(
    group_id: int, _session: AdminWriteSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
    if group_id in _compact_inflight or is_memory_compacting(group_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "该群正在整理记忆，请稍后再试")
    _compact_inflight.add(group_id)
    task = asyncio.create_task(_run_manual_compact(group_id))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return ok({"started": True})


@router.post("/agent/groups/{group_id}/memories/rebuild")
async def trigger_memory_rebuild(
    group_id: int, _session: AdminWriteSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
    if group_id in _compact_inflight or is_memory_compacting(group_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "该群正在整理记忆，请稍后再试")
    _compact_inflight.add(group_id)
    task = asyncio.create_task(_run_manual_rebuild(group_id))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return ok({"started": True, "rebuild": True})


@router.post("/agent/groups/{group_id}/memories")
async def create_memory(
    group_id: int, body: MemoryCreateBody, _session: AdminWriteSession
) -> dict[str, Any]:
    _reject_instruction_content(body.content)
    async with get_session() as db:
        group = await require_group(db, group_id)
        member_ids = set(body.related_user_ids)
        if body.subject_user_id is not None:
            member_ids.add(body.subject_user_id)
        receiver = await check_group_members(db, group, member_ids)
        portrait = receiver if body.type in {"profile", "core"} else None
        if portrait and member_ids != {body.subject_user_id}:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "Telegram 群画像只能关联该成员本人",
            )
        now = now_beijing()
        expires_at = (
            now + timedelta(days=body.expires_in_days)
            if body.expires_in_days is not None
            else None
        )
        row = AgentMemory(
            group_id=group_id,
            scope=portrait.memory_scope if portrait else "group",
            subject_user_id=body.subject_user_id or 0,
            memory_type=body.type,
            memory_key=body.key.strip(),
            content=body.content.strip(),
            evidence_message_ids=[],
            source_kind="manual",
            related_user_ids=sorted(member_ids),
            salience=body.salience,
            confidence=body.confidence,
            visibility=SCOPED_GROUP_VISIBILITY if portrait else "group",
            expires_at=expires_at,
        )
        db.add(row)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status.HTTP_409_CONFLICT, "同类型同 key 的记忆已存在"
            ) from None
        await db.refresh(row)
        result = serialize_memory(row)
    await hub.notify_change("agent_memory", str(row.id), group_id=group_id)
    return ok(result)


@router.put("/agent/groups/{group_id}/memories/{memory_id}")
async def update_memory(
    group_id: int, memory_id: int, body: MemoryPatchBody, _session: AdminWriteSession
) -> dict[str, Any]:
    updates = body.model_dump(exclude_unset=True, exclude={"version"})
    if not updates:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "没有可更新的字段")
    async with optimistic_write_lock, get_session() as db:
        await require_group(db, group_id)
        row = await load_visible_memory(db, group_id, memory_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "记忆不存在")
        check_version(row, body.version, version_of=memory_version)
        if "content" in updates:
            _reject_instruction_content(str(updates["content"]))
            new_content = str(updates["content"]).strip()
            if new_content != str(row.content or "") and row.source_kind != "manual":
                # 管理员改过的自动/自述条目转为手工维护，否则下一次自动整理
                # 会把人工更正悄悄覆盖回去。
                row.source_kind = "manual"
            row.content = new_content
        if "salience" in updates:
            row.salience = float(updates["salience"])
        if "confidence" in updates:
            row.confidence = float(updates["confidence"])
        if "expires_in_days" in updates:
            row.expires_at = (
                now_beijing() + timedelta(days=int(updates["expires_in_days"]))
                if updates["expires_in_days"] is not None
                else None
            )
        await db.commit()
        await db.refresh(row)
        result = serialize_memory(row)
    await hub.notify_change("agent_memory", str(memory_id), group_id=group_id)
    return ok(result)


@router.delete("/agent/groups/{group_id}/memories/{memory_id}")
async def delete_memory(
    group_id: int, memory_id: int, _session: AdminWriteSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        count = await delete_one_memory(db, group_id, memory_id)
        if not count:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "记忆不存在")
        await db.commit()
    await hub.notify_change("agent_memory", str(memory_id), group_id=group_id)
    return ok({"deleted": count})


@router.delete("/agent/groups/{group_id}/members/{user_id}/data")
async def delete_member_agent_data(
    group_id: int, user_id: EntityId, _session: AdminWriteSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        count = await delete_member_memories(db, group_id, user_id)
    await hub.notify_change(
        "agent_member_data", f"{group_id}:{user_id}", group_id=group_id
    )
    return ok({"deleted": count})


@router.delete("/agent/groups/{group_id}/data")
async def delete_group_agent_data(
    group_id: int, _session: AdminWriteSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        count = await delete_group_memories(db, group_id)
    await hub.notify_change("agent_group_data", str(group_id), group_id=group_id)
    return ok({"deleted": count})
