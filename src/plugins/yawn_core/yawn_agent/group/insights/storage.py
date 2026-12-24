"""整理任务、对话工具和管理员写入共用的关系匹配规则。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, tuple_

from src.plugins.yawn_core.data_models.agent_memory import AgentRelation

from .relations import SYMMETRIC_RELATION_TYPES, relation_pair_key

if TYPE_CHECKING:
    from collections.abc import Collection

    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

    from .relations import RelationKey


def matching_relations(
    group_id: int, receiver_bot_id: int, keys: Collection[RelationKey]
) -> Select[tuple[AgentRelation]]:
    """只取请求的端点与类型，兼容无方向关系的两种历史存储顺序。"""
    lookup = set(keys)
    lookup.update(
        (target, subject, kind)
        for subject, target, kind in keys
        if kind in SYMMETRIC_RELATION_TYPES
    )
    return select(AgentRelation).where(
        AgentRelation.group_id == group_id,
        AgentRelation.receiver_bot_id == receiver_bot_id,
        tuple_(
            AgentRelation.subject_user_id,
            AgentRelation.object_user_id,
            AgentRelation.relation_type,
        ).in_(lookup),
    )


async def existing_relations(
    session: AsyncSession | async_scoped_session,
    group_id: int,
    receiver_bot_id: int,
    keys: Collection[RelationKey],
) -> dict[RelationKey, AgentRelation]:
    stmt = matching_relations(group_id, receiver_bot_id, keys).order_by(
        (AgentRelation.source_kind == "manual").desc(),
        (AgentRelation.source_kind == "agent").desc(),
        AgentRelation.id,
    )
    edges: dict[RelationKey, AgentRelation] = {}
    for row in await session.scalars(stmt):
        key = relation_pair_key(
            row.subject_user_id, row.object_user_id, row.relation_type
        )
        edges.setdefault(key, row)
    return edges
