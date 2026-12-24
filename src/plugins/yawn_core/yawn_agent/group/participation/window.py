"""一次发言机会的事实快照。只取时间与身份元数据，发出前用消息游标复核。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
from src.plugins.yawn_core.yawn_agent.context.repository import AgentContextRepository
from src.plugins.yawn_core.yawn_agent.group.activity import visible_messages

from .timing import SAMPLE_SIZE, Pace, measure_pace

if TYPE_CHECKING:
    from datetime import datetime

    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig

_MIN_NATIVE_HISTORY = 2


@dataclass(frozen=True, slots=True)
class Window:
    message_id: int
    actor: int
    at: datetime
    pace: Pace


async def recent_window(
    session: Any,
    config: GroupAgentConfig,
    bot_id: int,
    now: datetime,
    *,
    telegram_turn: tuple[datetime, int, int] | None = None,
) -> Window | None:
    """QQ 使用已入库的最新消息。Telegram 的当前更新可能尚未入库，只补这一次。"""
    msg = GroupAgentMessage
    group_id = config.group_id
    window_minutes = config.proactive_active_window_minutes
    clauses = visible_messages(group_id, now, bot_id=bot_id)
    anchor = telegram_turn[0] if telegram_turn else now
    clauses.append(
        msg.received_at >= anchor - timedelta(minutes=max(1, window_minutes))
    )
    order = msg.id
    if telegram_turn is not None:
        clauses.extend(
            (
                AgentContextRepository.telegram_history_scope(group_id, bot_id),
                msg.message_id < telegram_turn[2],
                func.length(func.trim(msg.normalized_text)) > 0,
                func.coalesce(func.json_array_length(msg.media_refs), 0) == 0,
                func.coalesce(func.json_array_length(msg.forward_tree), 0) == 0,
            )
        )
        order = msg.message_id
    rows = (
        await session.execute(
            select(msg.received_at, msg.user_id, msg.role, msg.message_id)
            .where(*clauses)
            .order_by(order.desc())
            .limit(SAMPLE_SIZE)
        )
    ).all()
    if not rows:
        return None
    samples = [(at, user, role) for at, user, role, _ in rows]
    if telegram_turn is not None:
        at, actor, message_id = telegram_turn
        # 原生端只在已有群聊历史的群中插话，不能把当前更新计入历史门槛。
        if sum(role != "bot" for _, _, role in samples) < _MIN_NATIVE_HISTORY:
            return None
        samples.insert(0, (at, actor, "member"))
    else:
        at, actor, role, message_id = rows[0]
        if role == "bot":
            return None
    return Window(message_id, actor, at, measure_pace(samples))


async def has_later_update(
    session: Any, group_id: int, bot_id: int, message_id: int
) -> bool:
    """Telegram 的原生消息号在群内单调增长，当前消息可能在捕获路径上。"""
    msg = GroupAgentMessage
    return (
        await session.scalar(
            select(msg.id)
            .where(
                msg.group_id == group_id,
                msg.bot_id == bot_id,
                msg.message_id > message_id,
            )
            .limit(1)
        )
        is not None
    )


async def latest_message(session: Any, group_id: int, bot_id: int) -> int | None:
    """QQ 的 OneBot 消息号可为负数、也可能乱序，按库内自增主键取最新一条。"""
    msg = GroupAgentMessage
    return await session.scalar(
        select(msg.message_id)
        .where(msg.group_id == group_id, msg.bot_id == bot_id)
        .order_by(msg.id.desc())
        .limit(1)
    )
