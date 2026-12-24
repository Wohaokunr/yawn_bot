"""Explicit Telegram private voice delivery using the native voice message API."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.capabilities import MediaKind
from src.plugins.yawn_core.platform.outbound import OutboundMediaItem, OutboundMediaPlan
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound

if TYPE_CHECKING:
    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import Event


_OGG_HEADER_BYTES = 27
_OPUS_HEADER_BYTES = 19
_OGG_CONTINUED_SEGMENT = 255
_OGG_FIRST_PAGE = b"OggS\x00\x02"


def _has_opus_identification_packet(data: bytes) -> bool:
    """Screen the first Ogg page; this is not full bitstream validation."""
    if len(data) <= _OGG_HEADER_BYTES or not data.startswith(_OGG_FIRST_PAGE):
        return False
    segments = data[26]
    packet_at = _OGG_HEADER_BYTES + segments
    return (
        segments > 0
        and _OPUS_HEADER_BYTES <= data[_OGG_HEADER_BYTES] < _OGG_CONTINUED_SEGMENT
        and len(data) >= packet_at + data[_OGG_HEADER_BYTES]
        and data.startswith(b"OpusHead", packet_at)
    )


async def deliver_telegram_private_voice(
    bot: Bot, event: Event, audio: bytes
) -> tuple[str, ...] | None:
    """Deliver to this authorized event's chat, using the bot that received it.

    Only immutable Ogg/Opus bytes are accepted. Size is checked before trying
    the native voice method. No conversion, reclassification, file fallback,
    or automatic event registration is performed.
    """
    if not isinstance(event, PrivateMessageEvent):
        return None
    incoming = incoming_with_attachments_from_telegram(event)
    if incoming is None or incoming.scope != "private":
        return None
    if type(audio) is not bytes:
        msg = "Telegram 语音需要不可变的 OGG/Opus 字节。"
        raise TypeError(msg)
    item = OutboundMediaItem(MediaKind.VOICE, "speech.ogg", len(audio))
    plan = OutboundMediaPlan(incoming.chat, (item,))
    if not _has_opus_identification_packet(audio):
        msg = "Telegram 语音需要 OGG/Opus，未发送也未改为文件。"
        raise ValueError(msg)
    return await TelegramMediaOutbound(bot).send_media(plan, (audio,))
