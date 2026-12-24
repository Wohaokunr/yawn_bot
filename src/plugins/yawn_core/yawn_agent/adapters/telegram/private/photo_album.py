"""Prepare authorized Telegram photo or text albums, without routing or providers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    check_media_download,
)
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)
from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile
from src.plugins.yawn_core.yawn_agent.private.file_text import MAX_SOURCE_BYTES

from .document import (
    check_telegram_private_document_attachment,
    read_telegram_private_document_attachment,
)
from .photo import telegram_private_photo_input

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.telegram_album import AlbumKey, AlbumPart
    from src.plugins.yawn_core.platform.telegram_album_queue import PrivateAlbumQueue
    from src.plugins.yawn_core.yawn_agent.media.provider import MediaInput

_ALBUM_DEADLINE = 60.0
_MIN_PARTS = 2
_MIB = 1024 * 1024
_ALBUM_BUDGET_BYTES = 20 * _MIB  # Local aggregate budget, not a Telegram limit.
_DOCUMENT_PROMPT_CHARS = 3000


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPreparedAlbumPhoto:
    """Keep the original, untrusted caption attached to its image."""

    caption: str
    image: MediaInput


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPreparedAlbum:
    photos: tuple[TelegramPreparedAlbumPhoto, ...] = ()
    notice: str | None = None
    text: str | None = None


TelegramPreparedPhotoAlbum = TelegramPreparedAlbum


async def take_telegram_private_photo_album(
    bot: Bot, queue: PrivateAlbumQueue, key: AlbumKey
) -> TelegramPreparedPhotoAlbum | None:
    """Call only after authorizing this exact private key from native ingress.

    None means not available (including early, already consumed, or wrong bot).
    No model, conversation state, handler, or real message delivery is involved.
    Telegram does not announce album length; the queue provides parts seen
    within its window, not proof of network completeness.
    """
    if bot.self_id != str(key.bot_id):
        return None
    parts = queue.take_ready(key)
    if parts is None:
        return None
    return await prepare_telegram_private_photo_album(bot, parts)


async def prepare_telegram_private_photo_album(
    bot: Bot,
    parts: tuple[AlbumPart, ...],
    *,
    before_read: Callable[[], Awaitable[bool]] | None = None,
) -> TelegramPreparedAlbum:
    """Prepare the photos from an already-authorized, single-use batch."""
    return await _prepare_album(
        parts, AttachmentKind.PHOTO, lambda: _prepare_photos(bot, parts, before_read)
    )


async def prepare_telegram_private_document_album(
    bot: Bot,
    parts: tuple[AlbumPart, ...],
    *,
    before_read: Callable[[], Awaitable[bool]],
) -> TelegramPreparedAlbum:
    """Collect one turn of excerpts from authorized text documents only."""
    return await _prepare_album(
        parts,
        AttachmentKind.DOCUMENT,
        lambda: _prepare_documents(bot, parts, before_read),
    )


async def _prepare_album(
    parts: tuple[AlbumPart, ...],
    kind: AttachmentKind,
    prepare: Callable[[], Awaitable[TelegramPreparedAlbum]],
) -> TelegramPreparedAlbum:
    try:
        notice = _preflight(parts, kind)
        if notice is not None:
            return TelegramPreparedAlbum(notice=notice)
        return await asyncio.wait_for(prepare(), timeout=_ALBUM_DEADLINE)
    except MediaSizeLimitError as error:
        return TelegramPreparedAlbum(notice=str(error))
    except (TelegramFileDownloadError, asyncio.TimeoutError):
        return TelegramPreparedAlbum(notice="暂时无法下载这份 Telegram 相册。")


def _label(part: AlbumPart, index: int) -> str:
    if part.attachment.kind is AttachmentKind.PHOTO:
        return f"photo-{index}.jpg"
    return part.attachment.file_name or f"文档 {index}"


def _preflight(parts: tuple[AlbumPart, ...], kind: AttachmentKind) -> str | None:
    if len(parts) < _MIN_PARTS:
        return "没有收到足够的相册附件。"
    if any(p.attachment.kind is not kind for p in parts):
        return "暂时只支持纯照片或纯文本文件相册。"

    total = 0
    for index, part in enumerate(parts, 1):
        attachment = part.attachment
        size = attachment.size_bytes
        name = _label(part, index)
        if type(size) is not int or size <= 0:
            return f"无法确认「{name}」的大小，未读取相册。"
        check_media_download(Platform.TELEGRAM, file_name=name, size_bytes=size)
        if kind is AttachmentKind.DOCUMENT and (
            rejection := check_telegram_private_document_attachment(attachment)
        ):
            return (
                f"「{name}」不是可读取的文本文件，未读取相册。"
                if rejection.status == "unsupported"
                else (
                    f"「{name}」大小 {size:,} 字节，超过文字摘录上限 "
                    f"{MAX_SOURCE_BYTES // _MIB} MiB（{MAX_SOURCE_BYTES:,} 字节），"
                    "未读取相册。"
                )
            )
        total += size
    if total > _ALBUM_BUDGET_BYTES:
        return (
            f"这组 {len(parts)} 份附件合计 {total:,} 字节，超过整组读取的本地内存上限 "
            f"{_ALBUM_BUDGET_BYTES // _MIB} MiB（{_ALBUM_BUDGET_BYTES:,} 字节）。"
            "可以单独发给我。"
        )
    return None


async def _prepare_photos(
    bot: Bot,
    parts: tuple[AlbumPart, ...],
    before_read: Callable[[], Awaitable[bool]] | None,
) -> TelegramPreparedPhotoAlbum:
    downloader = TelegramFileDownload(bot)
    photos = []
    for index, part in enumerate(parts, 1):
        if before_read is not None and not await before_read():
            return TelegramPreparedPhotoAlbum()
        attachment = part.attachment
        data = await downloader.download(
            attachment.file_id,
            file_name=_label(part, index),
            size_bytes=attachment.size_bytes,
        )
        image = telegram_private_photo_input(
            TelegramPrivateFile(kind=AttachmentKind.PHOTO, data=data)
        )
        if image is None:
            return TelegramPreparedPhotoAlbum(notice="相册中有无法识别的照片。")
        photos.append(TelegramPreparedAlbumPhoto(part.caption, image))
    return TelegramPreparedPhotoAlbum(photos=tuple(photos))


async def _prepare_documents(
    bot: Bot, parts: tuple[AlbumPart, ...], before_read: Callable[[], Awaitable[bool]]
) -> TelegramPreparedAlbum:
    snippets = []
    limit = _DOCUMENT_PROMPT_CHARS // len(parts) - 2
    for index, part in enumerate(parts, 1):
        if not await before_read():
            return TelegramPreparedAlbum()
        result = await read_telegram_private_document_attachment(bot, part.attachment)
        name = _label(part, index)
        if not result.text:
            return TelegramPreparedAlbum(
                notice=f"未能读取相册中的「{name}」，未提交文字。"
            )
        snippet = f"文档 {index}「{name}」\n{part.caption.strip()[:80]}\n{result.text}"
        snippets.append(snippet[:limit])
    return TelegramPreparedAlbum(text="\n\n".join(snippets))
