"""Opt-in bridge from Telegram's typed private event to its album buffer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent

from .telegram import incoming_with_attachments_from_telegram
from .telegram_album import AlbumKey

if TYPE_CHECKING:
    from nonebot.adapters.telegram.event import Event

    from .message import IncomingMessage


_MAX_BOT_ID_DIGITS = 16


@dataclass(frozen=True, slots=True, repr=False)
class TelegramAlbumInput:
    """A projected event and its exact native routing key; no authorization grant."""

    key: AlbumKey
    message: IncomingMessage


def telegram_private_album_input(bot: Bot, event: Event) -> TelegramAlbumInput | None:
    """Call only after access checks. This does not buffer or dispatch."""
    if not isinstance(bot, Bot) or not isinstance(event, PrivateMessageEvent):
        return None
    bot_id, group = bot.self_id, event.media_group_id
    if (
        not group
        or not 0 < len(bot_id) <= _MAX_BOT_ID_DIGITS
        or not bot_id.isascii()
        or not bot_id.isdecimal()
        or bot_id.startswith("0")
    ):
        return None
    try:
        key = AlbumKey(int(bot_id), event.chat.id, group)
    except ValueError:
        return None
    incoming = incoming_with_attachments_from_telegram(event)
    if incoming is None or len(incoming.attachments) != 1:
        return None
    return TelegramAlbumInput(key, incoming)
