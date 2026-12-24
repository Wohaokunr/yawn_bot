"""Passive Telegram ingestion through the QQ group's raw-message store.

The adapter supplies a group-specific startup authorization. This module does
not register a matcher or schedule collection.
No media resolution, dialogue, platform requests or provider calls occur here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.model import MessageOriginUser
from nonebot.exception import SkippedException
from sqlalchemy import select

from src.plugins.yawn_core.command_identity import command_storage_ids
from src.plugins.yawn_core.data_models.agent_memory import AgentPrivacy
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
    native_message_from_telegram,
)
from src.plugins.yawn_core.yawn_agent.group.message_store import (
    GroupMessageOrigin,
    StoreResult,
    store_group_message,
)
from src.plugins.yawn_core.yawn_agent.group.messages import (
    ForwardNode,
    NormalizedMessage,
    SegmentNode,
)
from src.plugins.yawn_core.yawn_agent.runtime.config_store import agent_runtime_enabled

if TYPE_CHECKING:
    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.platform.message import IncomingMessage


@dataclass(frozen=True, slots=True)
class GroupCaptureGrant:
    bot_id: int
    chat_id: int
    bot_is_admin: bool
    privacy_disabled: bool
    bot_username: str | None = None


async def _allowed_member(
    session: AsyncSession | async_scoped_session, group: int, user: int
) -> bool:
    member = await session.get(UserGroup, (group, user))
    if member is None or not member.is_active:
        return False
    privacy = await session.get(AgentPrivacy, (group, user))
    return (
        privacy is None or not privacy.opted_out
    ) and await check_feature_permission(user, group, "group_agent", session)


async def _mapped_user(
    session: AsyncSession | async_scoped_session, native: str
) -> int | None:
    return await session.scalar(
        select(BotUser.user_id).where(
            BotUser.platform == Platform.TELEGRAM.value,
            BotUser.platform_id == native,
        )
    )


async def _forward_placeholder(
    session: AsyncSession | async_scoped_session, event: GroupMessageEvent, group: int
) -> NormalizedMessage:
    # Never copy forwarded content, files or hidden display names. Only identify
    # an origin if Telegram explicitly identifies a current, consenting member.
    native = native_message_from_telegram(event)
    origin = native.forward_origin if native is not None else None
    source = origin.sender_user if isinstance(origin, MessageOriginUser) else None
    if origin is None:
        source = event.forward_from
    target = None
    if source is not None and not source.is_bot:
        key = await _mapped_user(session, str(source.id))
        if key is not None and await _allowed_member(session, group, key):
            target = key
    return NormalizedMessage("[转发]", [], forward_tree=[ForwardNode(user_id=target)])


async def _normalize(  # noqa: PLR0913 - receiver metadata comes from the adapter
    session: AsyncSession | async_scoped_session,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    group: int,
    *,
    bot: int,
    grant: GroupCaptureGrant,
) -> NormalizedMessage:
    if (
        incoming.forwarded
        or event.forward_from is not None
        or event.forward_sender_name
    ):
        return await _forward_placeholder(session, event, group)
    parts = [
        "[提及]" if segment.type == "text_mention" else str(segment.data["text"])
        for segment in event.original_message
        if segment.is_text()
    ]
    text = "".join(parts)
    segments = [SegmentNode("text", {"text": text}, text)] if text else []
    mentions = []
    called_receiver = str(grant.bot_id) in incoming.mention_user_ids or (
        grant.bot_username
        and any(
            segment.type == "mention"
            and str(segment.data.get("text", "")).casefold()
            == f"@{grant.bot_username}".casefold()
            for segment in event.original_message
        )
    )
    if called_receiver:
        segments.append(SegmentNode("mention", {"user_id": bot}))
        mentions.append(bot)
    for native in incoming.mention_user_ids:
        if native == str(grant.bot_id):
            continue
        target = await _mapped_user(session, native)
        if target is not None and await _allowed_member(session, group, target):
            segments.append(SegmentNode("mention", {"user_id": target}))
            mentions.append(target)
    media = [
        {
            "type": item.kind.value,
            "platform": "telegram",
            "file_id": item.file_id,
            "size_bytes": item.size_bytes,
            "file_name": item.file_name,
        }
        for item in incoming.attachments
    ]
    reply = event.reply_to_message
    replies = []
    if (
        isinstance(reply, GroupMessageEvent)
        and reply.sender_chat is None
        and reply.chat.id == event.chat.id
        and incoming.reply_to_message_id
    ):
        if reply.from_.is_bot and reply.from_.id == grant.bot_id:
            replies.append({"message_id": reply.message_id, "user_id": bot})
        elif not reply.from_.is_bot:
            author = await _mapped_user(session, str(reply.from_.id))
            if author is not None and await _allowed_member(session, group, author):
                replies.append({"message_id": reply.message_id, "user_id": author})
    plain = text or " ".join(f"[{item.kind.value}]" for item in incoming.attachments)
    return NormalizedMessage(
        plain, segments, media_refs=media, reply_chain=replies, mentions=mentions
    )


async def group_agent_admission(
    session: AsyncSession | async_scoped_session,
    incoming: IncomingMessage,
    *,
    bot_id: int,
) -> tuple[int, int, int, GroupAgentConfig] | None:
    """Map consenting members, the exact Bot and group to shared storage."""
    return await group_agent_identity_admission(
        session, CommandActor(incoming.sender, incoming.chat), bot_id=bot_id,
    )


async def group_agent_identity_admission(
    session: AsyncSession | async_scoped_session,
    actor: CommandActor,
    *,
    bot_id: int,
) -> tuple[int, int, int, GroupAgentConfig] | None:
    """Check the authorized identity pair without fabricating a message."""
    try:
        user, group = await command_storage_ids(actor, session)
    except SkippedException:
        return None
    if group is None or group >= 0:
        return None
    config = await session.get(GroupAgentConfig, group)
    if (
        config is None
        or not await agent_runtime_enabled(
            session, group, config=config, platform=Platform.TELEGRAM
        )
        or not await _allowed_member(session, group, user)
    ):
        return None
    bot = await _mapped_user(session, str(bot_id))
    if bot is None:
        return None
    return user, group, bot, config


async def capture_telegram_group_message(
    session: AsyncSession | async_scoped_session,
    event: object,
    *,
    bot_id: int,
    grant: GroupCaptureGrant | None = None,
) -> StoreResult | Literal["skipped"]:
    """Persist one non-@ or @ event without participating in the conversation."""
    if (
        not isinstance(event, GroupMessageEvent)
        or grant is None
        or grant.bot_is_admin is not True
        or grant.privacy_disabled is not True
        or grant.bot_id != bot_id
        or grant.chat_id != event.chat.id
        or event.message_id <= 0
        or event.has_protected_content
        or event.from_.id == bot_id
    ):
        return "skipped"
    incoming = incoming_with_attachments_from_telegram(event, group_placeholders=True)
    if incoming is None or incoming.scope != "group":
        return "skipped"
    admission = await group_agent_admission(session, incoming, bot_id=bot_id)
    if admission is None:
        return "skipped"
    user, group, bot, config = admission
    message = await _normalize(session, event, incoming, group, bot=bot, grant=grant)
    origin = GroupMessageOrigin(
        bot, group, event.message_id, user, sender_name=event.from_.first_name
    )
    return await store_group_message(
        session,
        origin,
        message,
        retention_days=config.raw_retention_days,
        observe_native_mentions=True,
    )
