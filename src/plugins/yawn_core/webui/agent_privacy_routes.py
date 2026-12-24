# ruff: noqa: FAST002, TC001, TID252
"""Agent 成员隐私接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from nonebot_plugin_orm import get_session
from sqlalchemy import func, select

from ..data_models.agent_memory import AgentPrivacy
from ..yawn_agent.memory.compaction import delete_member_memories
from .config import API_PATH
from .deps import AdminReadSession, AdminWriteSession, ok, page_params
from .hub import hub
from .route_helpers import require_group
from .route_models import EntityId, PrivacyPatchBody
from .service import (
    iso,
    page_meta,
)

router = APIRouter(prefix=API_PATH)


@router.get("/agent/groups/{group_id}/privacy")
async def get_privacy(
    group_id: int,
    _session: AdminReadSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
    user_id: EntityId | None = Query(default=None, alias="userId"),
) -> dict[str, Any]:
    page, page_size = page_params(page, page_size)
    clause = AgentPrivacy.group_id == group_id
    if user_id is not None:
        clause = clause & (AgentPrivacy.user_id == user_id)
    async with get_session() as db:
        await require_group(db, group_id)
        total = int(
            await db.scalar(
                select(func.count()).select_from(AgentPrivacy).where(clause)
            )
            or 0
        )
        rows = list(
            (
                await db.execute(
                    select(AgentPrivacy)
                    .where(clause)
                    .order_by(AgentPrivacy.updated_at.desc(), AgentPrivacy.user_id)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
    return ok(
        [
            {
                "groupId": str(row.group_id),
                "userId": str(row.user_id),
                "optedOut": row.opted_out,
                "updatedAt": iso(row.updated_at),
            }
            for row in rows
        ],
        page_meta(page, page_size, total),
    )


@router.patch("/agent/groups/{group_id}/privacy/{user_id}")
async def patch_privacy(
    group_id: int,
    user_id: EntityId,
    body: PrivacyPatchBody,
    _session: AdminWriteSession,
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        privacy = await db.get(AgentPrivacy, (group_id, user_id))
        if privacy is None:
            privacy = AgentPrivacy(group_id=group_id, user_id=user_id)
            db.add(privacy)
        privacy.opted_out = body.opted_out
        if body.opted_out:
            # 与 /Agent隐私 命令同语义：退出即连带清除该成员已沉淀的记忆。
            await delete_member_memories(db, group_id, user_id)
        else:
            await db.commit()
        await db.refresh(privacy)
        result = {
            "groupId": str(privacy.group_id),
            "userId": str(privacy.user_id),
            "optedOut": privacy.opted_out,
            "updatedAt": iso(privacy.updated_at),
        }
    await hub.notify_change(
        "agent_member_data", f"{group_id}:{user_id}", group_id=group_id
    )
    return ok(result)
