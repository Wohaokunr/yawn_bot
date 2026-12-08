"""One raw group-message store for all adapters; no media I/O or dialogue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from nonebot import get_bots, logger
from nonebot.adapters.telegram import Bot as TelegramBot
from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.data_models.agent_memory import AgentRelation
from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
from src.plugins.yawn_core.data_models.group_feature import GroupFeature
from src.plugins.yawn_core.platform.identity import Platform

from .context import now_beijing
from .group_memory_scope import TelegramMemoryReceiver
from .group_mentions import RELATION_MENTION_TYPE, observe_mention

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


async def _store_native_mentions(
    session: AsyncSession | async_scoped_session,
    origin: GroupMessageOrigin,
    mentions: list[int],
    received_at: datetime,
) -> None:
    targets = set(mentions) - {origin.user_id, origin.bot_id}
    if not targets:
        return
    existing = await session.scalars(
        select(AgentRelation).where(
            AgentRelation.group_id == origin.group_id,
            AgentRelation.receiver_bot_id == origin.bot_id,
            AgentRelation.subject_user_id == origin.user_id,
            AgentRelation.object_user_id.in_(targets),
            AgentRelation.relation_type == RELATION_MENTION_TYPE,
        )
    )
    by_target = {edge.object_user_id: edge for edge in existing}
    for user_id in sorted(targets):
        edge = by_target.get(user_id)
        observed = observe_mention(
            origin.group_id, (origin.user_id, user_id), received_at, edge=edge
        )
        if edge is None:
            observed.receiver_bot_id = origin.bot_id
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


def telegram_raw_only_groups() -> Select[tuple[int]]:
    """Telegram groups stay out of the QQ proactive speech scheduler."""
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


async def telegram_group_compaction_receiver(
    session: AsyncSession | async_scoped_session, group_id: int
) -> TelegramMemoryReceiver | None:
    """Resolve the exact Bot for the live room/compaction grant, never 'any Bot'."""
    if group_id >= 0:
        return None
    from src.yawn_telegram_adapter import Adapter as TelegramAdapter

    chat_id = await session.scalar(
        select(BotGroup.platform_id)
        .join(GroupFeature, GroupFeature.group_id == BotGroup.group_id)
        .join(GroupAgentConfig, GroupAgentConfig.group_id == BotGroup.group_id)
        .where(
            BotGroup.group_id == group_id,
            BotGroup.platform == Platform.TELEGRAM.value,
            GroupFeature.feature == "group_agent",
            GroupFeature.enabled.is_(True),
            GroupAgentConfig.enabled.is_(True),
        )
    )
    if not chat_id:
        return None
    granted = {
        bot.self_id
        for bot in get_bots().values()
        if isinstance(bot, TelegramBot)
        and isinstance(bot.adapter, TelegramAdapter)
        and bot.adapter.allows_group_memory_compaction(bot, int(chat_id))
    }
    if len(granted) != 1:
        return None
    native_id = granted.pop()
    bot_id = await session.scalar(
        select(BotUser.user_id).where(
            BotUser.platform == Platform.TELEGRAM.value,
            BotUser.platform_id == native_id,
        )
    )
    return (
        TelegramMemoryReceiver(group_id, bot_id, int(native_id), int(chat_id))
        if bot_id is not None
        else None
    )


def telegram_group_memory_bot(receiver: TelegramMemoryReceiver) -> TelegramBot | None:
    """Retrieve the approved exact receiver for bounded live member lookups."""
    from src.yawn_telegram_adapter import Adapter as TelegramAdapter

    bot = get_bots().get(str(receiver.native_bot_id))
    if (
        isinstance(bot, TelegramBot)
        and isinstance(bot.adapter, TelegramAdapter)
        and bot.adapter.allows_group_memory_compaction(bot, receiver.native_chat_id)
    ):
        return bot
    return None


async def expire_telegram_group_messages(
    session: AsyncSession,
    now: datetime,
    *,
    compacting_receivers: list[tuple[int, int]] | None = None,
) -> None:
    """Apply raw retention. An active receiver preserves its own pending rows."""
    stmt = delete(GroupAgentMessage).where(
        GroupAgentMessage.group_id.in_(telegram_raw_only_groups()),
        GroupAgentMessage.expires_at < now,
    )
    if compacting_receivers:
        stmt = stmt.where(
            tuple_(GroupAgentMessage.group_id, GroupAgentMessage.bot_id).not_in(
                compacting_receivers
            )
        )
    await session.execute(stmt)
    await session.commit()
