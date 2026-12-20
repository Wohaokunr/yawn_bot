# ruff: noqa: TID252
"""Agent 管理台各入口共用的可见范围和群成员查询。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status
from sqlalchemy import BigInteger, cast, exists, func, or_, select

from ..data_models.agent_memory import AgentMemory, AgentPrivacy, AgentRelation
from ..data_models.bot_user import BotUser
from ..data_models.group_agent_message import GroupAgentMessage
from ..data_models.user_group import UserGroup
from ..platform.identity import Platform
from ..superuser import superuser_full_access
from ..yawn_agent.context import now_beijing
from ..yawn_agent.memory_retrieval import (
    active_group_memory_clauses,
    opted_out_user_ids,
)

if TYPE_CHECKING:
    from datetime import datetime

    from ..data_models.bot_group import BotGroup


def visible_message_clauses(now: datetime) -> tuple[Any, ...]:
    """列表、统计和排行都只纳入保留期内且成员未退出的消息。"""
    return (
        GroupAgentMessage.expires_at >= now,
        GroupAgentMessage.received_at <= now,
        ~exists().where(
            AgentPrivacy.group_id == GroupAgentMessage.group_id,
            AgentPrivacy.user_id == GroupAgentMessage.user_id,
            AgentPrivacy.opted_out.is_(True),
        ),
    )


async def check_group_members(db: Any, group: BotGroup, member_ids: set[int]) -> None:
    if not member_ids:
        return
    if group.platform == Platform.QQ.value:
        if any(user_id < 0 for user_id in member_ids):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "QQ 成员标识必须为正整数"
            )
        if member_ids.intersection(await opted_out_user_ids(db, group.group_id)):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "不可关联已隐私退出的成员"
            )
        return

    opted_out = exists().where(
        AgentPrivacy.group_id == group.group_id,
        AgentPrivacy.user_id == UserGroup.user_id,
        AgentPrivacy.opted_out.is_(True),
    )
    eligible = set(
        (
            await db.scalars(
                select(UserGroup.user_id)
                .join(BotUser, BotUser.user_id == UserGroup.user_id)
                .where(
                    UserGroup.group_id == group.group_id,
                    UserGroup.user_id.in_(member_ids),
                    UserGroup.is_active.is_(True),
                    BotUser.platform == group.platform,
                    ~opted_out,
                )
            )
        ).all()
    )
    if eligible != member_ids:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "只可关联本群当前的同平台成员，已隐私退出的成员不可关联",
        )


def is_guest_view(session: Any) -> bool:
    """访客和个人账号（群管理员）都只看精简投影：没有来源、证据数等治理字段。

    超级管理员用 QQ 个人账号登录时和运维管理员一样看完整字段（全权开着时）。
    """

    role = getattr(session, "role", "admin")
    if role == "user" and superuser_full_access(getattr(session, "user_id", None)):
        return False
    return role in {"guest", "user"}


def visible_memory_clauses(group_id: int, opted_out: set[int]) -> list[Any]:
    """群管理接口只读写仍可见的记忆，主体和关联成员均须通过隐私过滤。"""
    clauses = active_group_memory_clauses(group_id, now_beijing())
    if not opted_out:
        return clauses
    related = func.json_each(AgentMemory.related_user_ids).table_valued("value")
    has_related_optout = exists(
        select(1)
        .select_from(related)
        .where(cast(related.c.value, BigInteger).in_(opted_out))
    )
    return [
        *clauses,
        AgentMemory.subject_user_id.not_in(opted_out),
        ~has_related_optout,
    ]


def visible_relation_clauses(group_id: int, opted_out: set[int]) -> list[Any]:
    clauses: list[Any] = [AgentRelation.group_id == group_id]
    if opted_out:
        clauses.extend(
            (
                AgentRelation.subject_user_id.not_in(opted_out),
                AgentRelation.object_user_id.not_in(opted_out),
            )
        )
    return clauses


async def member_names(db: Any, group_id: int, user_ids: set[int]) -> dict[int, str]:
    if not user_ids:
        return {}
    rows = (
        await db.execute(
            select(UserGroup.user_id, UserGroup.group_nickname, BotUser.nickname)
            .outerjoin(BotUser, BotUser.user_id == UserGroup.user_id)
            .where(UserGroup.group_id == group_id, UserGroup.user_id.in_(user_ids))
        )
    ).all()
    return {
        int(user_id): str(group_nickname or nickname or user_id)
        for user_id, group_nickname, nickname in rows
    }


async def matching_member_ids(db: Any, group_id: int, keyword: str) -> list[int]:
    pattern = f"%{keyword}%"
    rows = (
        await db.execute(
            select(UserGroup.user_id)
            .outerjoin(BotUser, BotUser.user_id == UserGroup.user_id)
            .where(
                UserGroup.group_id == group_id,
                or_(
                    BotUser.nickname.ilike(pattern),
                    UserGroup.group_nickname.ilike(pattern),
                ),
            )
            .limit(200)
        )
    ).scalars()
    return [int(user_id) for user_id in rows]
