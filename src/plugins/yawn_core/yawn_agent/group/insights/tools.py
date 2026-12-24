"""成员关系工具。复用对话上下文的查询与整理任务的匹配规则，不在此提交事务。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from src.plugins.yawn_core.data_models.agent_memory import AgentRelation
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.yawn_agent.context.repository import AgentContextRepository
from src.plugins.yawn_core.yawn_agent.memory.hygiene import sanitize_fact
from src.plugins.yawn_core.yawn_agent.memory.retrieval import opted_out_user_ids
from src.plugins.yawn_core.yawn_agent.tools.support import (
    DEFAULT_RELATION_TOOL_LIMIT,
    MAX_RELATION_TOOL_LIMIT,
    _tool_result_limit,
)

from .relations import (
    RELATION_MENTION_TYPE,
    effective_relation_confidence,
    normalize_relation_type,
    ranked_relations,
    relation_pair_key,
)
from .signals import relation_bot_ids
from .storage import existing_relations

if TYPE_CHECKING:
    from datetime import datetime

    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext


# 有效置信度低于该值的关系边（沉寂已久的弱观察）不再返回给模型。
_MIN_RELATION_EFFECTIVE_CONFIDENCE = 0.2
# Agent 重复观察同一关系时的置信度增量与上限；未经管理员确认不超过 0.9。
_AGENT_RELATION_STEP = 0.05
_AGENT_RELATION_CAP = 0.9
# 调用者不是关系任何一方时（替别人记关系），初始置信度更低。
_AGENT_RELATION_THIRD_PARTY_CONFIDENCE = 0.45


async def list_user_relations(
    context: ToolExecutionContext,
    args: dict[str, Any],
    *,
    now: datetime,
    receiver_bot_id: int,
) -> list[dict[str, Any]]:
    session, group_id = context.session, context.group_id
    if session is None:
        raise PermissionError("关系查询需要数据库会话")
    subject_id = int(args["user_id"])
    opted_out = await opted_out_user_ids(session, group_id)
    if subject_id in opted_out:
        return []
    candidates = await AgentContextRepository(session).load_relations(
        group_id,
        opted_out=opted_out,
        participant_ids={subject_id},
        receiver_bot_id=receiver_bot_id,
    )
    limit = _tool_result_limit(
        args,
        default=DEFAULT_RELATION_TOOL_LIMIT,
        maximum=MAX_RELATION_TOOL_LIMIT,
    )
    rows = ranked_relations(
        candidates, now, limit=limit, min_confidence=_MIN_RELATION_EFFECTIVE_CONFIDENCE
    )
    # Telegram 适配层核验并换回平台 ID；QQ 只查本次命中的端点。
    names: dict[int, str] = {}
    if not receiver_bot_id and rows:
        endpoints = {
            uid for row in rows for uid in (row.subject_user_id, row.object_user_id)
        }
        members = await session.execute(
            select(UserGroup.user_id, UserGroup.group_nickname).where(
                UserGroup.group_id == group_id, UserGroup.user_id.in_(endpoints)
            )
        )
        names = {uid: nickname or str(uid) for uid, nickname in members.all()}
    return [
        {
            "subject_user_id": row.subject_user_id,
            "subject_name": names.get(row.subject_user_id),
            "object_user_id": row.object_user_id,
            "object_name": names.get(row.object_user_id),
            "type": row.relation_type,
            "note": sanitize_fact(row.note) or "",
            "source": row.source_kind,
            "effective_confidence": round(
                effective_relation_confidence(row.confidence, row.last_seen_at, now), 3
            ),
            "last_seen_days": max(0, (now - (row.last_seen_at or now)).days),
        }
        for row in rows
    ]


async def _check_endpoints(
    context: ToolExecutionContext, subject: int, target: int, receiver_bot_id: int
) -> None:
    if subject == target:
        raise ValueError("关系两端不能是同一个人")
    endpoints = {subject, target}
    bots = relation_bot_ids(receiver_bot_id)
    if not receiver_bot_id:
        bots.add(int(getattr(context.bot, "self_id", 0) or 0))
    if endpoints & bots:
        raise ValueError("机器人来往不属于成员关系")
    members = await context.session.scalars(
        select(UserGroup.user_id).where(
            UserGroup.group_id == context.group_id,
            UserGroup.is_active.is_(True),
            UserGroup.user_id.in_(endpoints),
        )
    )
    if endpoints != set(members):
        raise ValueError("关系双方都必须是本群成员")
    opted_out = await opted_out_user_ids(context.session, context.group_id)
    if context.actor_user_id in opted_out or endpoints & opted_out:
        raise PermissionError("调用者或关系一方已隐私退出，不得记录")


async def record_user_relation(
    context: ToolExecutionContext,
    args: dict[str, Any],
    *,
    now: datetime,
    receiver_bot_id: int,
) -> dict[str, Any]:
    session, group_id = context.session, context.group_id
    if session is None or context.actor_user_id is None:
        raise PermissionError("关系记录需要明确的调用者和数据库会话")
    subject = int(args["subject_user_id"])
    target = int(args["object_user_id"])
    kind = normalize_relation_type(args.get("type"))
    note = sanitize_fact(str(args.get("note") or "")) or ""
    if not kind or kind == RELATION_MENTION_TYPE:
        raise ValueError("请输入可公开的成员关系，提及由消息记录自动统计")
    await _check_endpoints(context, subject, target, receiver_bot_id)
    key = relation_pair_key(subject, target, kind)
    existing = await existing_relations(session, group_id, receiver_bot_id, [key])
    edge = existing.get(key)
    actor_is_party = context.actor_user_id in (subject, target)
    if edge is None:
        session.add(
            AgentRelation(
                group_id=group_id,
                receiver_bot_id=receiver_bot_id,
                subject_user_id=subject,
                object_user_id=target,
                relation_type=kind,
                source_kind="agent",
                note=note,
                confidence=0.6
                if actor_is_party
                else _AGENT_RELATION_THIRD_PARTY_CONFIDENCE,
                evidence_count=1,
                last_seen_at=now,
            )
        )
        return {"ok": True, "created": True, "type": kind}
    if edge.source_kind == "manual":
        raise PermissionError("该关系由管理员维护，无法通过对话修改")
    edge.evidence_count += 1
    edge.confidence = min(
        _AGENT_RELATION_CAP,
        max(float(edge.confidence or 0.0), 0.5) + _AGENT_RELATION_STEP,
    )
    if edge.source_kind == "auto" and actor_is_party:
        edge.source_kind = "agent"
    if note and not edge.note:
        edge.note = note
    edge.last_seen_at = now
    return {
        "ok": True,
        "created": False,
        "type": kind,
        "note": sanitize_fact(edge.note) or "",
    }
