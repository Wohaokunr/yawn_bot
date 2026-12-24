# ruff: noqa: FAST002, TID252
"""Agent 群消息查询接口。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from nonebot_plugin_orm import get_session
from sqlalchemy import func, or_, select

from ..data_models.bot_group import BotGroup
from ..data_models.group_agent_message import GroupAgentMessage
from ..platform.runtime import selected_platforms
from ..yawn_agent.context.models import now_beijing
from .agent_route_helpers import visible_message_clauses
from .config import API_PATH
from .deps import AdminReadSession, ok, page_params
from .route_helpers import require_group
from .service import (
    BEIJING_TZ,
    page_meta,
    serialize_agent_message,
)

router = APIRouter(prefix=API_PATH)


def _hour_clauses(hour: datetime) -> tuple[Any, ...]:
    if hour.tzinfo is not None:
        hour = hour.astimezone(BEIJING_TZ).replace(tzinfo=None)
    start = hour.replace(minute=0, second=0, microsecond=0)
    return (
        GroupAgentMessage.received_at >= start,
        GroupAgentMessage.received_at < start + timedelta(hours=1),
    )


@router.get("/agent/activity")
async def get_hour_groups(
    _session: AdminReadSession,
    hour: datetime,
    platform: Literal["qq", "telegram"] | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=12, alias="pageSize", ge=1, le=100),
) -> dict[str, Any]:
    """概览按小时展开到群，不返回消息或成员信息。"""
    scope = selected_platforms(platform)
    stmt = (
        select(
            BotGroup.group_id, BotGroup.group_name, BotGroup.platform,
            func.count().label("messages"),
            func.count().filter(GroupAgentMessage.role == "bot").label("bots"),
            func.count().over().label("groups"),
        )
        .select_from(GroupAgentMessage)
        .join(BotGroup, BotGroup.group_id == GroupAgentMessage.group_id)
        .where(
            *visible_message_clauses(now_beijing()), *_hour_clauses(hour),
            BotGroup.platform.in_(scope),
        )
        .group_by(BotGroup.group_id, BotGroup.group_name, BotGroup.platform)
        .order_by(func.count().desc(), BotGroup.group_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    async with get_session() as db:
        rows = (await db.execute(stmt)).all()
    return ok(
        [
            {
                "groupId": str(row.group_id),
                "groupName": row.group_name,
                "platform": row.platform,
                "members": row.messages - row.bots,
                "bot": row.bots,
            }
            for row in rows
        ],
        page_meta(page, page_size, rows[0].groups if rows else 0),
    )


@router.get("/agent/groups/{group_id}/messages")
async def get_agent_messages(  # noqa: PLR0913,PLR0917
    group_id: int,
    _session: AdminReadSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
    search: str = Query(default="", max_length=120),
    role: str = Query(default="", max_length=24),
    message_id: int | None = Query(
        default=None, alias="messageId", ge=-(2**63), lt=2**63
    ),
    platform_filter: Annotated[
        Literal["qq", "telegram"] | None, Query(alias="platform")
    ] = None,
    hour: datetime | None = None,
) -> dict[str, Any]:
    page, page_size = page_params(page, page_size)
    now = now_beijing()
    clauses = [GroupAgentMessage.group_id == group_id, *visible_message_clauses(now)]
    if hour is not None:
        clauses.extend(_hour_clauses(hour))
    if role:
        clauses.append(GroupAgentMessage.role == role)
    if message_id is not None:
        clauses.append(GroupAgentMessage.message_id == message_id)
    if search:
        pattern = f"%{search}%"
        clauses.append(
            or_(
                GroupAgentMessage.normalized_text.ilike(pattern),
                GroupAgentMessage.sender_name.ilike(pattern),
            )
        )
    async with get_session() as db:
        platform = (await require_group(db, group_id)).platform
        if platform_filter is not None and platform != platform_filter:
            return ok([], {**page_meta(page, page_size, 0), "platform": platform})
        total = int(
            await db.scalar(
                select(func.count()).select_from(GroupAgentMessage).where(*clauses)
            )
            or 0
        )
        rows = list(
            (
                await db.execute(
                    select(GroupAgentMessage)
                    .where(*clauses)
                    .order_by(GroupAgentMessage.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
    return ok(
        [serialize_agent_message(row) for row in rows],
        {**page_meta(page, page_size, total), "platform": platform},
    )
