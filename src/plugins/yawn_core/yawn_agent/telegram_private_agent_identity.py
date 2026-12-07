"""Read-only identity and existing AI permission checks for Telegram private text."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.exception import SkippedException

from src.plugins.yawn_core.command_identity import command_storage_ids
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.event_access import command_actor
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)

if TYPE_CHECKING:
    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.platform.identity import ChatIdentity


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivateAgentIdentity:
    """Bind the Telegram user identity to its canonical, non-platform DB key."""

    user: ChatIdentity
    storage_user_id: int


async def resolve_telegram_private_agent_identity(
    event: object,
    session: AsyncSession | async_scoped_session,
    *,
    allow_media: bool = False,
) -> TelegramPrivateAgentIdentity | None:
    """Resolve for the current turn, without creating or changing any records.

    A match is not authorization to enable the Agent, run tools, or send
    content to a model. Agent-specific switch and guest policy are separate.
    Never fall back to a bare Telegram ID or to QQ when a row is missing.
    """
    if not isinstance(event, PrivateMessageEvent):
        return None
    actor = command_actor(event)
    if actor is None and allow_media:
        media = incoming_with_attachments_from_telegram(event)
        if media is not None and media.attachments and not media.forwarded:
            actor = CommandActor(media.sender, media.chat)
    return await resolve_telegram_private_command_actor(actor, session)


async def resolve_telegram_private_command_actor(
    actor: CommandActor | None, session: AsyncSession | async_scoped_session
) -> TelegramPrivateAgentIdentity | None:
    """Apply the same Telegram private mapping and permission without an event."""
    if (
        actor is None
        or actor.sender.platform is not Platform.TELEGRAM
        or actor.scope != "private"
    ):
        return None
    try:
        user_id, group_id = await command_storage_ids(actor, session)
    except SkippedException:
        return None
    if group_id is not None or not await check_feature_permission(
        user_id, None, "ai_chat", session
    ):
        return None
    return TelegramPrivateAgentIdentity(actor.sender, user_id)
