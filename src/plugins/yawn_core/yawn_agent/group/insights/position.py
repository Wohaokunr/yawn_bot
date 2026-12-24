"""按群、接收 Bot 和允许读取的成员聚合互动。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, ProgrammingError

from src.plugins.yawn_core.data_models.agent_bot_bond import AgentBotBond
from src.plugins.yawn_core.data_models.agent_memory import AgentPrivacy
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.yawn_agent.memory.bot_bond import bond_table_missing

_RECENT_DAYS = 14
_CIRCLE_SIZE = 3


@dataclass(frozen=True, slots=True)
class GroupPosition:
    """各项单位均为人，同一人可同时属于多项。"""

    callers: int
    recipients: int
    partners: int
    regulars: int
    recent: int

    @property
    def description(self) -> str:
        """只陈述有结构证据的往来，不推断情绪、管理权或群友意愿。"""
        if self.regulars >= _CIRCLE_SIZE:
            place = "我和好几位群友在不同日子都有来往，有过一来一回的交流"
        elif self.regulars:
            place = "我和一小圈群友有持续来往，彼此接过话"
        elif self.partners:
            place = "我和群友已有一来一回的交流，还看不出固定的相处方式"
        elif self.callers and self.recipients:
            place = "群友找过我，我也向群友搭过话，还没有明确的来回交流"
        elif self.callers:
            place = "有人主动找过我，还没有明确的接话记录"
        elif self.recipients:
            place = "我向群友搭过话，还没见到明确的回应"
        else:
            return ""
        if not self.recent:
            return f"{place}。这两周没看到新的直接互动"
        return place


async def group_positions(
    session: Any,
    group_ids: set[int],
    *,
    now: datetime,
    bot_id: int | None = None,
    allowed_members: set[int] | None = None,
) -> dict[tuple[int, int], GroupPosition]:
    """一次聚合，不复制成员资料。Telegram 只在实时核验过的成员范围内计算。"""
    if not group_ids or (allowed_members is not None and not allowed_members):
        return {}
    if allowed_members is None and any(gid < 0 for gid in group_ids):
        return {}
    bond = AgentBotBond
    known = bond.member_to_bot_count > 0
    replied = bond.bot_to_member_count > 0
    exchanged = bond.exchange_count > 0
    present = (
        ~select(AgentPrivacy.user_id)
        .where(
            AgentPrivacy.group_id == bond.group_id,
            AgentPrivacy.user_id == bond.user_id,
            AgentPrivacy.opted_out.is_(True),
        )
        .exists()
    )
    active = (
        ~select(UserGroup.user_id)
        .where(
            UserGroup.group_id == bond.group_id,
            UserGroup.user_id == bond.user_id,
            UserGroup.is_active.is_(False),
        )
        .exists()
    )

    def count(condition: Any) -> Any:
        return func.count().filter(condition)

    query = select(
        bond.group_id,
        bond.bot_id,
        count(known),
        count(replied),
        count(exchanged),
        count(exchanged & (bond.active_days > 1)),
        count(
            bond.last_interaction_at.between(now - timedelta(days=_RECENT_DAYS), now)
        ),
    ).where(
        bond.group_id.in_(group_ids),
        bond.user_id != bond.bot_id,
        known | replied | exchanged,
        present,
        active,
    )
    if bot_id is not None:
        query = query.where(bond.bot_id == bot_id)
    if allowed_members is not None:
        query = query.where(bond.user_id.in_(allowed_members))
    try:
        rows = await session.execute(query.group_by(bond.group_id, bond.bot_id))
    except (OperationalError, ProgrammingError) as error:
        if bond_table_missing(error):
            return {}
        raise
    return {(group, bot): GroupPosition(*counts) for group, bot, *counts in rows}
