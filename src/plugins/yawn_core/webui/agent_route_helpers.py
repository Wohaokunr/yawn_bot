# ruff: noqa: TID252
"""Agent 管理台各入口共用的可见范围和群成员查询。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status
from sqlalchemy import BigInteger, and_, cast, exists, func, or_, select

from ..data_models.agent_memory import AgentMemory, AgentPrivacy, AgentRelation
from ..data_models.bot_user import BotUser
from ..data_models.group_agent_message import GroupAgentMessage
from ..data_models.user_group import UserGroup
from ..platform.identity import Platform
from ..superuser import superuser_full_access
from ..yawn_agent.adapters.telegram.group.retention import (
    telegram_group_compaction_receiver,
)
from ..yawn_agent.context.models import now_beijing
from ..yawn_agent.memory.retrieval import (
    active_group_memory_clauses,
    opted_out_user_ids,
)
from ..yawn_agent.memory.scope import (
    SCOPED_GROUP_VISIBILITY,
    TelegramMemoryReceiver,
    group_memory_members,
)
from .route_helpers import require_group

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy import Select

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


async def check_group_members(
    db: Any, group: BotGroup, member_ids: set[int]
) -> TelegramMemoryReceiver | None:
    if not member_ids:
        return None
    if group.platform == Platform.QQ.value:
        if any(user_id < 0 for user_id in member_ids):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "QQ 成员标识必须为正整数"
            )
        if member_ids.intersection(await opted_out_user_ids(db, group.group_id)):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "不可关联已隐私退出的成员"
            )
        return None

    if group.platform != Platform.TELEGRAM or member_ids != await group_memory_members(
        db, group.group_id, users=member_ids
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "只可关联本群当前已允许记忆的同平台成员",
        )
    return await telegram_group_compaction_receiver(db, group.group_id)


def is_guest_view(session: Any) -> bool:
    """访客和个人账号（群管理员）都只看精简投影：没有来源、证据数等治理字段。

    超级管理员用 QQ 个人账号登录时和运维管理员一样看完整字段（全权开着时）。
    """

    role = getattr(session, "role", "admin")
    if role == "user" and superuser_full_access(getattr(session, "user_id", None)):
        return False
    return role in {"guest", "user"}


@dataclass(frozen=True, slots=True)
class GroupVisibility:
    """同一次操作只解析一次群与接收 Bot，所有筛选均在分页/计数前生效。"""

    group_id: int
    platform: str
    opted_out: set[int]
    receiver: TelegramMemoryReceiver | None
    members: set[int]
    guest: bool

    @property
    def telegram(self) -> bool:
        return self.platform == Platform.TELEGRAM

    def memories(self) -> list[Any]:
        now = now_beijing()
        local = and_(*active_group_memory_clauses(self.group_id, now))
        if self.opted_out:
            related = func.json_each(AgentMemory.related_user_ids).table_valued("value")
            local &= and_(
                AgentMemory.subject_user_id.not_in(self.opted_out),
                ~exists(
                    select(1)
                    .select_from(related)
                    .where(cast(related.c.value, BigInteger).in_(self.opted_out))
                ),
            )
        if self.guest or not self.receiver:
            return [local]
        # 只开放当前 Bot 的单人画像。共同经历走关系详情，摘要走群洞悉。
        subject = AgentMemory.subject_user_id
        related_ids = AgentMemory.related_user_ids
        portrait = and_(
            AgentMemory.group_id == self.group_id,
            AgentMemory.scope == self.receiver.memory_scope,
            AgentMemory.visibility == SCOPED_GROUP_VISIBILITY,
            AgentMemory.memory_type.in_(("core", "profile")),
            subject.in_(self.members),
            func.json_array_length(related_ids) == 1,
            func.json_extract(related_ids, "$[0]") == subject,
            AgentMemory.expires_at.is_(None) | (AgentMemory.expires_at >= now),
        )
        return [local | portrait]

    def relations(self) -> list[Any]:
        clauses: list[Any] = [
            AgentRelation.group_id == self.group_id,
            AgentRelation.subject_user_id != AgentRelation.object_user_id,
        ]
        if self.opted_out:
            clauses.extend((
                AgentRelation.subject_user_id.not_in(self.opted_out),
                AgentRelation.object_user_id.not_in(self.opted_out),
            ))
        if self.telegram:
            if self.guest or self.receiver is None:
                return [False]
            clauses.extend((
                AgentRelation.receiver_bot_id == self.receiver.bot_id,
                AgentRelation.subject_user_id.in_(self.members),
                AgentRelation.object_user_id.in_(self.members),
            ))
        else:
            clauses.append(AgentRelation.receiver_bot_id >= 0)
        return clauses


async def group_visibility(
    db: Any, group_id: int, *, guest: bool = False, platform: str | None = None
) -> GroupVisibility:
    if platform is None:
        platform = (await require_group(db, group_id)).platform
    opted_out = await opted_out_user_ids(db, group_id)
    receiver = None
    if platform == Platform.TELEGRAM and not guest:
        receiver = await telegram_group_compaction_receiver(db, group_id)
    members = await group_memory_members(db, group_id) if receiver else set()
    return GroupVisibility(group_id, platform, opted_out, receiver, members, guest)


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


def matching_member_ids(group_id: int, keyword: str) -> Select[tuple[int]]:
    """按字面匹配昵称和群名片，交由外层查询统一过滤、计数及分页。"""
    return (
        select(UserGroup.user_id)
        .outerjoin(BotUser, BotUser.user_id == UserGroup.user_id)
        .where(
            UserGroup.group_id == group_id,
            or_(
                BotUser.nickname.icontains(keyword, autoescape=True),
                UserGroup.group_nickname.icontains(keyword, autoescape=True),
            ),
        )
    )
