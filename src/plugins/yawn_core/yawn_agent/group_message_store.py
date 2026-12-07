"""One raw group-message store for all adapters; no media I/O or dialogue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from nonebot import logger
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
from src.plugins.yawn_core.platform.identity import Platform

from .context import now_beijing

if TYPE_CHECKING:
    from datetime import datetime

    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

    from .message_parser import NormalizedMessage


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


async def store_group_message(
    session: AsyncSession | async_scoped_session,
    origin: GroupMessageOrigin,
    message: NormalizedMessage,
    *,
    retention_days: int,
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
            group = await session.get(BotGroup, origin.group_id)
            if group is not None:
                group.last_active_at = received_at
        await session.commit()
    except SQLAlchemyError:
        logger.warning("群聊 Agent 消息落库失败，已回滚")
        await session.rollback()
        return "failed"
    return "stored" if inserted else "duplicate"


def telegram_raw_only_groups() -> Select[tuple[int]]:
    """These captures are not eligible for model compaction or proactive speech."""
    return select(BotGroup.group_id).where(BotGroup.platform == Platform.TELEGRAM.value)


async def is_telegram_raw_only_group(
    session: AsyncSession | async_scoped_session, group_id: int
) -> bool:
    # The identity allocator always uses negative keys for newly registered TG
    # groups. Verify the platform too: an odd legacy QQ key is not Telegram.
    return (
        group_id < 0
        and await session.scalar(
            telegram_raw_only_groups().where(BotGroup.group_id == group_id)
        )
        is not None
    )


async def expire_telegram_group_messages(session: AsyncSession, now: datetime) -> None:
    """Apply raw retention even when the capture route is disabled or offline."""
    await session.execute(
        delete(GroupAgentMessage).where(
            GroupAgentMessage.group_id.in_(telegram_raw_only_groups()),
            GroupAgentMessage.expires_at < now,
        )
    )
    await session.commit()
