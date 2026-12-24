"""Telegram 群消息的保留范围和获准整理记忆的接收者。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot import get_bots
from nonebot.adapters.telegram import Bot as TelegramBot
from sqlalchemy import delete, select, tuple_

from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
from src.plugins.yawn_core.data_models.group_feature import GroupFeature
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.yawn_agent.memory.scope import TelegramMemoryReceiver

if TYPE_CHECKING:
    from datetime import datetime

    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession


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
