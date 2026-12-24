# ruff: noqa: TID252
"""One raw group-message store for all adapters; no media I/O or dialogue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from nonebot import logger
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage

from ..context.models import now_beijing
from .insights.evidence import observe_mention
from .insights.relations import RELATION_MENTION_TYPE
from .insights.storage import existing_relations

if TYPE_CHECKING:
    from datetime import datetime

    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession

    from .messages import NormalizedMessage


@dataclass(frozen=True, slots=True)
class GroupMessageOrigin:
    bot_id: int
    group_id: int
    message_id: int
    user_id: int
    sender_name: str | None = None
    role: str = "member"
    title: str | None = None


StoreResult = Literal["stored", "duplicate", "failed"]


async def _store_native_mentions(
    session: AsyncSession | async_scoped_session,
    origin: GroupMessageOrigin,
    mentions: list[int],
    received_at: datetime,
) -> None:
    targets = set(mentions) - {origin.user_id, origin.bot_id}
    if not targets:
        return
    keys = [
        (origin.user_id, target, RELATION_MENTION_TYPE) for target in sorted(targets)
    ]
    existing = await existing_relations(session, origin.group_id, origin.bot_id, keys)
    for key in keys:
        edge = existing.get(key)
        observed = observe_mention(
            origin.group_id, (key[0], key[1]), received_at,
            edge=edge, receiver_bot_id=origin.bot_id,
        )
        if edge is None:
            session.add(observed)


async def store_group_message(
    session: AsyncSession | async_scoped_session,
    origin: GroupMessageOrigin,
    message: NormalizedMessage,
    *,
    retention_days: int,
    observe_native_mentions: bool = False,
) -> StoreResult:
    """Write a normalized, authorized input once under its canonical group key."""
    stored = message.storage_dict()
    received_at = now_beijing()
    insert_stmt = sqlite_insert(GroupAgentMessage).values(
        bot_id=origin.bot_id,
        group_id=origin.group_id,
        message_id=origin.message_id,
        user_id=origin.user_id,
        sender_name=origin.sender_name,
        role=origin.role,
        title=origin.title,
        normalized_text=message.plain_text,
        segments=stored["segments"],
        reply_chain=stored["reply_chain"],
        forward_tree=stored["forward_tree"],
        media_refs=stored["media_refs"],
        received_at=received_at,
        expires_at=received_at + timedelta(days=max(1, min(retention_days, 365))),
    )
    try:
        result = await session.execute(
            insert_stmt.on_conflict_do_nothing(
                index_elements=["bot_id", "group_id", "message_id"]
            )
        )
        inserted = int(getattr(result, "rowcount", 0) or 0) > 0
        if inserted:
            if observe_native_mentions:
                await _store_native_mentions(
                    session, origin, message.mentions, received_at
                )
            group = await session.get(BotGroup, origin.group_id)
            if group is not None:
                group.last_active_at = received_at
        await session.commit()
    except SQLAlchemyError:
        logger.warning("群聊 Agent 消息落库失败，已回滚")
        await session.rollback()
        return "failed"
    return "stored" if inserted else "duplicate"
