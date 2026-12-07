"""Explicit, non-dispatching download for a single authorized private attachment."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent

from .message import AttachmentKind
from .telegram import incoming_with_attachments_from_telegram
from .telegram_file import TelegramFileDownload

if TYPE_CHECKING:
    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import Event

    from .message import Attachment


_ASR_AUDIO_MIMES = frozenset({"audio/wav", "audio/x-wav", "audio/ogg", "audio/opus"})


_SUPPORTED = frozenset(
    {AttachmentKind.PHOTO, AttachmentKind.VOICE, AttachmentKind.DOCUMENT}
)


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivateFile:
    """Bytes from the bounded Telegram download, not validated decoder input."""

    kind: AttachmentKind
    data: bytes


def telegram_private_file_attachment(event: Event) -> Attachment | None:
    """Project one supported non-album attachment; this does not grant access."""
    if not isinstance(event, PrivateMessageEvent) or event.media_group_id is not None:
        return None
    incoming = incoming_with_attachments_from_telegram(event)
    if incoming is None or len(incoming.attachments) != 1:
        return None
    (attachment,) = incoming.attachments
    if attachment.kind is AttachmentKind.STICKER:
        return attachment if attachment.sticker_format == "static" else None
    if attachment.kind is AttachmentKind.AUDIO:
        return (
            attachment
            if (attachment.mime_type or "").lower() in _ASR_AUDIO_MIMES
            and not incoming.forwarded
            and not event.has_protected_content
            else None
        )
    if attachment.kind is AttachmentKind.ANIMATION:
        mime = (attachment.mime_type or "").lower()
        looks_like_gif = mime == "image/gif" or (
            not mime and (attachment.file_name or "").lower().endswith(".gif")
        )
        return (
            attachment
            if looks_like_gif
            and not incoming.forwarded
            and not event.has_protected_content
            else None
        )
    return attachment if attachment.kind in _SUPPORTED else None


async def download_telegram_private_file(
    bot: Bot, event: Event
) -> TelegramPrivateFile | None:
    """Call with the receiving bot only after authorizing this private event.

    Non-media, unsupported media, and albums are left to their own paths.
    Size-limit and transport errors stay distinct; no implicit decoding,
    persistence, response, retries or network fallback is added here.
    """
    attachment = telegram_private_file_attachment(event)
    if attachment is None:
        return None
    data = await TelegramFileDownload(bot).download(
        attachment.file_id,
        file_name=attachment.file_name,
        size_bytes=attachment.size_bytes,
    )
    return TelegramPrivateFile(kind=attachment.kind, data=data)
