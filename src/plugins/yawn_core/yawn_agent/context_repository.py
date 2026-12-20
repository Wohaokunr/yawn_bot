# ruff: noqa: E501,PLR0913,TID252
"""Agent Prompt 上下文的顺序化 DB Repository。

同一个 AsyncSession 上保持串行 await，但减少往返次数；这里集中维护真实查询形状，
便于用 EXPLAIN 和长期 metrics 验证热路径。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.exc import OperationalError, ProgrammingError

from ..data_models.agent_memory import AgentMemory, AgentPrivacy, AgentRelation
from ..data_models.bot_group import BotGroup
from ..data_models.bot_user import BotUser
from ..data_models.checkin_user import CheckinUser
from ..data_models.group_agent_config import GroupAgentConfig
from ..data_models.group_agent_message import GroupAgentMessage
from ..data_models.user_feature import UserFeature
from ..data_models.user_group import UserGroup
from .group_memory_scope import qq_memory_clauses

if TYPE_CHECKING:
    from collections.abc import Sequence

LOCAL_MEMORY_CANDIDATE_LIMIT = 260
RECENT_MEMORY_DAYS = 21
SHARED_SUMMARY_MAX_AGE_DAYS = 14
MIN_MENTION_RELATION_EVIDENCE = 2


@dataclass(frozen=True, slots=True)
class MemberStanding:
    """成员在签到/好感系统里的现状：随成员查询一起取回，不额外往返。"""

    affinity: int
    streak_days: int
    last_checkin_date: Any


@dataclass(frozen=True, slots=True)
class ContextScopeMetadata:
    group: BotGroup | None
    opted_out_user_ids: frozenset[int]


class AgentContextRepository:
    """一轮 context build 专用的有界查询入口。"""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.query_count = 0
        # load_members 顺带取回的全局好感与本群签到状态，user_id → MemberStanding。
        self.member_standing: dict[int, MemberStanding] = {}

    async def _execute(self, statement: Any) -> Any:
        self.query_count += 1
        return await self.session.execute(statement)

    async def load_scope_metadata(self, group_id: int) -> ContextScopeMetadata:
        rows = (
            await self._execute(
                select(BotGroup, AgentPrivacy.user_id)
                .outerjoin(
                    AgentPrivacy,
                    and_(
                        AgentPrivacy.group_id == BotGroup.group_id,
                        AgentPrivacy.opted_out.is_(True),
                    ),
                )
                .where(BotGroup.group_id == group_id)
            )
        ).all()
        if not rows:
            return ContextScopeMetadata(None, frozenset())
        group = rows[0][0]
        opted_out = frozenset(int(user_id) for _group, user_id in rows if user_id is not None)
        return ContextScopeMetadata(group, opted_out)

    async def load_recent_messages(
        self,
        group_id: int,
        now: datetime,
        *,
        bot_id: int | None,
        opted_out: set[int] | frozenset[int],
        message_cutoff: datetime | None,
        exclude_message_id: int | Sequence[int] | None,
        telegram_before_id: int | None = None,
        telegram_history: bool = False,
    ) -> list[GroupAgentMessage]:
        statement = select(GroupAgentMessage).where(
            GroupAgentMessage.group_id == group_id,
            (
                GroupAgentMessage.expires_at.is_(None)
                | (GroupAgentMessage.expires_at >= now)
            ),
        )
        if message_cutoff is not None:
            statement = statement.where(GroupAgentMessage.received_at <= message_cutoff)
        if opted_out:
            statement = statement.where(GroupAgentMessage.user_id.not_in(opted_out))
        if bot_id is not None:
            statement = statement.where(GroupAgentMessage.bot_id == bot_id)
        telegram_history = telegram_history or telegram_before_id is not None
        if telegram_history:
            if bot_id is None:
                return []
            statement = statement.where(self._telegram_history_scope(group_id, bot_id))
        if telegram_before_id is not None:
            statement = statement.where(GroupAgentMessage.message_id < telegram_before_id)
        excluded = (
            [int(exclude_message_id)]
            if isinstance(exclude_message_id, int)
            else [int(item) for item in exclude_message_id or ()]
        )
        if len(excluded) == 1:
            statement = statement.where(GroupAgentMessage.message_id != excluded[0])
        elif excluded:
            # 入口合批的回合会把多条消息一起作为当前回合，历史里不能重复出现。
            statement = statement.where(GroupAgentMessage.message_id.not_in(excluded))
        # Telegram updates may finish persisting out of order; native room message
        # IDs (unlike row IDs) are the chronology used by the before-ID boundary.
        newest = (
            GroupAgentMessage.id
            if not telegram_history
            else GroupAgentMessage.message_id
        )
        return list(
            (
                await self._execute(
                    statement.order_by(newest.desc()).limit(40)
                )
            )
            .scalars()
            .all()
        )

    @staticmethod
    def _telegram_history_scope(group_id: int, bot_id: int) -> Any:
        actor = GroupAgentMessage.user_id
        allowed_member = exists(
            select(UserGroup.user_id).where(
                UserGroup.group_id == group_id,
                UserGroup.user_id == actor,
                UserGroup.is_active.is_(True),
            )
        ) & ~exists(
            select(UserFeature.user_id).where(
                UserFeature.group_id == group_id,
                UserFeature.user_id == actor,
                UserFeature.feature == "group_agent",
                UserFeature.enabled.is_(False),
            )
        )
        telegram_author = exists(
            select(BotUser.user_id).where(
                BotUser.user_id == actor, BotUser.platform == "telegram"
            )
        )
        return telegram_author & (
            ((actor == bot_id) & (GroupAgentMessage.role == "bot"))
            | (allowed_member & (GroupAgentMessage.role != "bot"))
        )

    async def load_members(
        self, group_id: int, relevant_member_ids: set[int]
    ) -> list[UserGroup]:
        if not relevant_member_ids:
            return []
        # 同一次往返顺带取全局好感和本群连签（左连接，没有记录就是 None）。
        joined = (
            select(
                UserGroup,
                BotUser.affinity,
                CheckinUser.streak_days,
                CheckinUser.last_checkin_date,
            )
            .outerjoin(BotUser, BotUser.user_id == UserGroup.user_id)
            .outerjoin(
                CheckinUser,
                and_(
                    CheckinUser.group_id == UserGroup.group_id,
                    CheckinUser.user_id == UserGroup.user_id,
                ),
            )
            .where(
                UserGroup.group_id == group_id,
                UserGroup.user_id.in_(relevant_member_ids),
            )
            .order_by(UserGroup.last_seen_at.desc())
        )
        try:
            rows = (await self._execute(joined)).all()
        except (OperationalError, ProgrammingError) as error:
            # 只建了部分表的环境（单元测试、半迁移的库）：退回只查成员，
            # 失败的那次准备语句不算一次数据往返。
            if "no such table" not in str(error).lower() and "does not exist" not in str(error).lower():
                raise
            self.query_count -= 1
            return list(
                (
                    await self._execute(
                        select(UserGroup)
                        .where(
                            UserGroup.group_id == group_id,
                            UserGroup.user_id.in_(relevant_member_ids),
                        )
                        .order_by(UserGroup.last_seen_at.desc())
                    )
                )
                .scalars()
                .all()
            )
        members: list[UserGroup] = []
        for member, affinity_points, streak, last_date in rows:
            members.append(member)
            self.member_standing[int(member.user_id)] = MemberStanding(
                affinity=int(affinity_points or 0),
                streak_days=int(streak or 0),
                last_checkin_date=last_date,
            )
        return members

    async def load_local_memories(
        self,
        group_id: int,
        now: datetime,
        *,
        focus_ids: list[int],
    ) -> list[AgentMemory]:
        """一次扫描构造 summary/profile/recent/salience 共用候选池。"""

        base = [
            AgentMemory.group_id == group_id,
            AgentMemory.memory_type != "bond",
            *qq_memory_clauses(),
            (AgentMemory.expires_at.is_(None) | (AgentMemory.expires_at >= now)),
        ]
        focus_condition = (
            AgentMemory.subject_user_id.in_(focus_ids)
            & AgentMemory.memory_type.in_(("core", "profile", "manual"))
            if focus_ids
            else None
        )
        recent_cutoff = now - timedelta(days=RECENT_MEMORY_DAYS)
        priority = case(
            *((focus_condition, 0),) if focus_condition is not None else (),
            (AgentMemory.memory_type == "summary", 1),
            (AgentMemory.updated_at >= recent_cutoff, 2),
            else_=3,
        )
        type_priority = case(
            (AgentMemory.memory_type == "core", 0),
            (AgentMemory.memory_type == "profile", 1),
            (AgentMemory.memory_type == "manual", 2),
            else_=3,
        )
        return list(
            (
                await self._execute(
                    select(AgentMemory)
                    .where(*base)
                    .order_by(
                        priority,
                        type_priority,
                        AgentMemory.salience.desc(),
                        AgentMemory.updated_at.desc(),
                        AgentMemory.id.desc(),
                    )
                    .limit(LOCAL_MEMORY_CANDIDATE_LIMIT)
                )
            )
            .scalars()
            .all()
        )

    async def load_shared_public_summaries(
        self, group_id: int, now: datetime
    ) -> list[AgentMemory]:
        return list(
            (
                await self._execute(
                    select(AgentMemory)
                    .join(
                        GroupAgentConfig,
                        GroupAgentConfig.group_id == AgentMemory.group_id,
                    )
                    .where(
                        AgentMemory.group_id != group_id,
                        AgentMemory.memory_type == "summary",
                        AgentMemory.scope == "group",
                        AgentMemory.visibility == "public",
                        AgentMemory.memory_key.startswith("public_daily:"),
                        AgentMemory.expires_at.is_not(None),
                        AgentMemory.expires_at >= now,
                        # 只共享近期话题：两周前别的群聊过什么对当前对话几乎没有帮助。
                        AgentMemory.updated_at
                        >= now - timedelta(days=SHARED_SUMMARY_MAX_AGE_DAYS),
                        GroupAgentConfig.cross_group_visibility == "public_summary",
                        # 来源群关掉 Agent 总开关后，它的摘要也不再外流。
                        GroupAgentConfig.enabled.is_(True),
                    )
                    .order_by(AgentMemory.updated_at.desc())
                    .limit(20)
                )
            )
            .scalars()
            .all()
        )

    async def exclude_opted_out(self, rows: Sequence[AgentMemory]) -> list[AgentMemory]:
        """同一条跨群/私聊读取规则，按来源群批量排除已退出的主体和关联人。"""
        if not rows:
            return []
        blocked = set(
            (
                await self._execute(
                    select(AgentPrivacy.group_id, AgentPrivacy.user_id).where(
                        AgentPrivacy.group_id.in_({row.group_id for row in rows}),
                        AgentPrivacy.opted_out.is_(True),
                    )
                )
            ).all()
        )
        return [
            row
            for row in rows
            if (row.group_id, row.subject_user_id) not in blocked
            and not any((row.group_id, int(uid)) in blocked for uid in row.related_user_ids or [])
        ]

    async def load_relations(
        self,
        group_id: int,
        *,
        opted_out: set[int] | frozenset[int],
        participant_ids: set[int],
        receiver_bot_id: int = 0,
    ) -> list[AgentRelation]:
        if not participant_ids:
            return []
        return list(
            (
                await self._execute(
                    select(AgentRelation)
                    .where(
                        AgentRelation.group_id == group_id,
                        AgentRelation.receiver_bot_id == receiver_bot_id,
                        AgentRelation.subject_user_id.not_in(opted_out),
                        AgentRelation.object_user_id.not_in(opted_out),
                        or_(
                            AgentRelation.source_kind != "mention",
                            AgentRelation.evidence_count
                            >= MIN_MENTION_RELATION_EVIDENCE,
                        ),
                        or_(
                            AgentRelation.subject_user_id.in_(participant_ids),
                            AgentRelation.object_user_id.in_(participant_ids),
                        ),
                    )
                    .order_by(AgentRelation.confidence.desc())
                    .limit(60)
                )
            )
            .scalars()
            .all()
        )

    async def load_activity_window(
        self,
        group_id: int,
        now: datetime,
        *,
        bot_id: int | None,
        exclude_user_ids: set[int] | frozenset[int],
        retention_at: datetime,
        telegram_before_id: int | None = None,
    ) -> dict[str, Any]:
        clauses: list[Any] = [
            GroupAgentMessage.group_id == group_id,
            (
                GroupAgentMessage.expires_at.is_(None)
                | (GroupAgentMessage.expires_at >= retention_at)
            ),
            GroupAgentMessage.received_at <= now,
        ]
        if exclude_user_ids:
            clauses.append(GroupAgentMessage.user_id.not_in(exclude_user_ids))
        if bot_id is not None:
            clauses.append(GroupAgentMessage.bot_id == bot_id)
        if telegram_before_id is not None and bot_id is not None:
            clauses.extend((
                self._telegram_history_scope(group_id, bot_id),
                GroupAgentMessage.message_id < telegram_before_id,
                func.length(func.trim(GroupAgentMessage.normalized_text)) > 0,
                func.coalesce(func.json_array_length(GroupAgentMessage.media_refs), 0) == 0,
                func.coalesce(func.json_array_length(GroupAgentMessage.forward_tree), 0) == 0,
            ))
        in_window = GroupAgentMessage.received_at >= now - timedelta(hours=1)
        in_5m = GroupAgentMessage.received_at >= now - timedelta(minutes=5)
        is_member = GroupAgentMessage.role != "bot"
        row = (
            await self._execute(
                select(
                    func.max(GroupAgentMessage.received_at),
                    func.max(case((in_window & is_member, GroupAgentMessage.received_at))),
                    func.sum(case((in_5m, 1), else_=0)),
                    func.sum(
                        case(
                            (
                                GroupAgentMessage.received_at
                                >= now - timedelta(minutes=20),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    func.sum(case((in_window, 1), else_=0)),
                    func.sum(case((in_window & is_member, 1), else_=0)),
                    func.sum(case((in_5m & is_member, 1), else_=0)),
                    func.count(
                        func.distinct(
                            case((in_5m & is_member, GroupAgentMessage.user_id))
                        )
                    ),
                    func.count(
                        func.distinct(case((in_window, GroupAgentMessage.user_id)))
                    ),
                    func.sum(
                        case(
                            (
                                in_window
                                & GroupAgentMessage.normalized_text.contains("@"),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    func.sum(
                        case(
                            (
                                in_window
                                & (func.json_array_length(GroupAgentMessage.reply_chain) > 0),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                ).where(*clauses)
            )
        ).one()
        return {
            "last_message_at": row[0],
            "last_member_message_at": row[1],
            "messages_5m": int(row[2] or 0),
            "messages_20m": int(row[3] or 0),
            "messages_60m": int(row[4] or 0),
            "member_messages_60m": int(row[5] or 0),
            "member_messages_5m": int(row[6] or 0),
            "member_participants_5m": int(row[7] or 0),
            "participants_60m": int(row[8] or 0),
            "mentions_60m": int(row[9] or 0),
            "replies_60m": int(row[10] or 0),
        }


__all__ = ["AgentContextRepository", "ContextScopeMetadata"]
