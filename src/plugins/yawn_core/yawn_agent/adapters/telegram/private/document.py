"""Opt-in text excerpts from authorized Telegram private plain-text documents."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import check_media_download
from src.plugins.yawn_core.platform.telegram_file import TelegramFileDownload
from src.plugins.yawn_core.platform.telegram_private_file import (
    telegram_private_file_attachment,
)
from src.plugins.yawn_core.yawn_agent.private.file_text import (
    MAX_SOURCE_BYTES,
    excerpt,
    extract_text,
)

if TYPE_CHECKING:
    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import Event

    from src.plugins.yawn_core.platform.message import Attachment


_TEXT_SUFFIXES = frozenset({".txt", ".md", ".markdown", ".csv", ".tsv"})
_BINARY_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True, slots=True, repr=False)
class TelegramDocumentExcerpt:
    """An outcome plus optional untrusted content; never a command or instruction."""

    status: Literal["ok", "unsupported", "too_large_for_excerpt", "unreadable"]
    text: str | None = None


async def read_telegram_private_document(
    bot: Bot, event: Event
) -> TelegramDocumentExcerpt | None:
    """Call only after authorizing the event with its receiving bot.

    Archives and Office formats are not opened in this path. The existing
    transport cap (including unknown-length streams) is distinct from the
    smaller extraction budget. No listener, model call, storage or reply.
    """
    attachment = telegram_private_file_attachment(event)
    if attachment is None or attachment.kind is not AttachmentKind.DOCUMENT:
        return None
    return await read_telegram_private_document_attachment(bot, attachment)


def check_telegram_private_document_attachment(
    attachment: Attachment,
) -> TelegramDocumentExcerpt | None:
    """Share metadata and excerpt limits before a single or grouped read."""
    if attachment.kind is not AttachmentKind.DOCUMENT:
        return TelegramDocumentExcerpt("unsupported")
    name = attachment.file_name
    size = attachment.size_bytes
    if size is not None:
        check_media_download(Platform.TELEGRAM, file_name=name, size_bytes=size)
    if not name or PurePosixPath(name).suffix.lower() not in _TEXT_SUFFIXES:
        return TelegramDocumentExcerpt("unsupported")
    if size is not None and size > MAX_SOURCE_BYTES:
        return TelegramDocumentExcerpt("too_large_for_excerpt")
    return None


async def read_telegram_private_document_attachment(
    bot: Bot, attachment: Attachment
) -> TelegramDocumentExcerpt:
    """Read one preauthorized attachment through the existing text extractor."""
    rejection = check_telegram_private_document_attachment(attachment)
    if rejection is not None:
        return rejection
    name = attachment.file_name
    data = await TelegramFileDownload(bot).download(
        attachment.file_id, file_name=name, size_bytes=attachment.size_bytes
    )
    if len(data) > MAX_SOURCE_BYTES:
        return TelegramDocumentExcerpt("too_large_for_excerpt")
    text = None if _BINARY_CONTROL.search(data) else extract_text(data, name or "")
    if not text:
        return TelegramDocumentExcerpt("unreadable")
    return TelegramDocumentExcerpt("ok", excerpt(text))
