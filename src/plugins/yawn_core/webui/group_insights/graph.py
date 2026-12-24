"""在同一可见范围下组装成员网络、群背景和各 Bot 的互动。"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.webui.agent_route_helpers import group_visibility
from src.plugins.yawn_core.webui.service import iso
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.group.insights.position import group_positions
from src.plugins.yawn_core.yawn_agent.memory.bot_bond import (
    bond_summary,
    prefetch_bonds,
)
from src.plugins.yawn_core.yawn_agent.memory.hygiene import contains_pii, reject_reason
from src.plugins.yawn_core.yawn_agent.memory.scope import summary_visible_to_group
from src.plugins.yawn_core.yawn_agent.prompts.persona import effective_persona_card

from .records import RELATION_GRAPH_LIMIT, graph_edges, recent_relations

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.webui.agent_route_helpers import GroupVisibility


async def _group_story(
    session: AsyncSession,
    scope: GroupVisibility,
    *,
    active: dict[int, str],
) -> dict[str, Any]:
    """仅投影真实的 Bot 来往，访客永远不加载摘要、个人资料和经历原文。"""
    now = now_beijing()
    group_id, guest, receiver = scope.group_id, scope.guest, scope.receiver
    users = set(active) - scope.opted_out
    if scope.telegram:
        if receiver is None or guest:
            return {}
        users &= scope.members
    bonds = await prefetch_bonds(
        session, group_id, user_ids=users, bot_id=receiver.bot_id if receiver else None
    )
    story: dict[str, Any] = {}
    if bonds:
        config = await session.get(GroupAgentConfig, group_id)
        persona = effective_persona_card(config).name or "Bot"
        positions = await group_positions(
            session,
            {group_id},
            now=now,
            allowed_members=users,
            bot_id=receiver.bot_id if receiver else None,
        )
        bots: dict[int, dict[str, Any]] = {}
        for (bot, user), row in sorted(bonds.items()):
            position = positions.get((group_id, bot))
            if not position or bot == user or bot in scope.opted_out:
                continue
            if not (
                row.member_to_bot_count or row.bot_to_member_count or row.exchange_count
            ):
                continue
            data = bond_summary(row, now)
            if bot not in bots:
                bots[bot] = {
                    "name": persona,
                    "place": position.description,
                    "contacts": [],
                    **(
                        {}
                        if guest
                        else {
                            "botId": str(bot),
                            "interactionMembers": {
                                "callers": position.callers,
                                "recipients": position.recipients,
                                "exchanged": position.partners,
                                "regular": position.regulars,
                                "recent": position.recent,
                            },
                        }
                    ),
                }
            bots[bot]["contacts"].append(
                {
                    "userId": str(user),
                    "name": active[user],
                    "stage": data["stage"],
                    "stageLabel": data["stage_label"],
                    "label": data["label"],
                    "lastInteractionAt": iso(row.last_interaction_at),
                }
            )
        story["agents"] = list(bots.values())
    if not guest and (background := await _group_background(session, scope, now)):
        story["background"] = background
    return story


async def _group_background(
    session: AsyncSession, scope: GroupVisibility, now: datetime
) -> dict[str, Any] | None:
    receiver = scope.receiver
    if receiver:
        summaries = [
            *receiver.summary_clauses,
            AgentMemory.memory_key.startswith("tg_daily:", autoescape=True),
            AgentMemory.expires_at >= now,
        ]
    else:
        summaries = [
            *scope.memories(),
            AgentMemory.memory_type == "summary",
            AgentMemory.visibility == "group",
            AgentMemory.subject_user_id == 0,
            ~AgentMemory.memory_key.startswith("public_daily:"),
        ]
    rows = await session.scalars(
        select(AgentMemory)
        .where(*summaries)
        .order_by(AgentMemory.updated_at.desc(), AgentMemory.id.desc())
        .limit(6)
    )
    for summary in rows:
        if receiver and not summary_visible_to_group(summary, scope.members):
            continue
        if not reject_reason(summary.content) and not contains_pii(summary.content):
            return {
                "text": summary.content[:360],
                "updatedAt": iso(summary.updated_at),
            }
    return None


async def load_relation_graph(
    session: AsyncSession, group_id: int, *, guest: bool = False
) -> dict[str, Any]:
    """关系图谱数据。

    管理员保留全群成员节点以支持治理视图；访客仅返回实际出现在可展示
    关系边中的节点，避免通过孤立节点泄露 opted-out 或无关群成员。
    """

    scope = await group_visibility(session, group_id, guest=guest)
    opted_out = scope.opted_out
    relation_rows = list(
        await session.scalars(recent_relations(scope).limit(RELATION_GRAPH_LIMIT + 1))
    )
    relation_truncated = len(relation_rows) > RELATION_GRAPH_LIMIT
    if relation_truncated:
        relation_rows = relation_rows[:RELATION_GRAPH_LIMIT]

    degrees = Counter(
        uid
        for row in relation_rows
        for uid in (row.subject_user_id, row.object_user_id)
    )
    visible_members = [
        UserGroup.group_id == group_id,
        UserGroup.user_id.not_in(opted_out),
    ]
    if scope.telegram:
        visible_members.append(UserGroup.user_id.in_(scope.members))
    member_rows = list(
        (
            await session.execute(
                select(UserGroup, BotUser)
                .join(BotUser, BotUser.user_id == UserGroup.user_id)
                .where(*visible_members)
                .order_by(UserGroup.user_id)
                .limit(RELATION_GRAPH_LIMIT + 1)
            )
        ).all()
    )
    member_truncated = len(member_rows) > RELATION_GRAPH_LIMIT
    if member_truncated:
        member_rows = member_rows[:RELATION_GRAPH_LIMIT]

    nodes: dict[int, dict[str, Any]] = {}
    active = {
        int(user.user_id): (
            membership.group_nickname or user.nickname or str(user.user_id)
        )
        for membership, user in member_rows
        if membership.is_active
    }
    for membership, user in member_rows:
        user_id = int(user.user_id)
        if guest and user_id not in degrees:
            continue
        nodes[user_id] = {
            "userId": str(user.user_id),
            "nickname": user.nickname,
            "groupNickname": membership.group_nickname,
            "role": membership.role,
            "linked": user_id in degrees,
            "degree": degrees.get(user_id, 0),
        }
    # 关系端点可能已不在成员表（退群残留），补齐为昵称回退节点，避免边悬空。
    for user_id, degree in degrees.items():
        if user_id not in nodes:
            nodes[user_id] = {
                "userId": str(user_id),
                "nickname": "",
                "groupNickname": None,
                "role": "member",
                "linked": True,
                "degree": degree,
            }

    meta = {"relationTruncated": relation_truncated}
    if not guest:
        # 这是管理员治理视图的成员表截断信息；访客没有必要知道群成员表规模。
        meta["memberTruncated"] = member_truncated
        if scope.telegram and scope.receiver is None:
            meta["receiverUnavailable"] = True
    return {
        **await _group_story(session, scope, active=active),
        "nodes": [nodes[key] for key in sorted(nodes)],
        "edges": graph_edges(relation_rows, guest=guest),
        "meta": meta,
    }
