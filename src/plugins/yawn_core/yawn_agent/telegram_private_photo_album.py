"""Prepare an authorized Telegram photo album without routing or provider calls."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.capabilities import platform_capabilities
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)
from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile

from .telegram_private_photo import telegram_private_photo_input

if TYPE_CHECKING:
    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.telegram_album import AlbumKey, AlbumPart
    from src.plugins.yawn_core.platform.telegram_album_queue import PrivateAlbumQueue

    from .media_provider import MediaInput

_ALBUM_DEADLINE = 60.0
_MIN_PARTS = 2


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPreparedAlbumPhoto:
    """Keep the original, untrusted caption attached to its image."""

    caption: str
    image: MediaInput


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPreparedPhotoAlbum:
    photos: tuple[TelegramPreparedAlbumPhoto, ...] = ()
    notice: str | None = None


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
    bot: Bot, parts: tuple[AlbumPart, ...]
) -> TelegramPreparedPhotoAlbum:
    """Prepare the photos from an already-authorized, single-use batch."""
    notice = _preflight(parts)
    if notice is not None:
        return TelegramPreparedPhotoAlbum(notice=notice)
    try:
        return await asyncio.wait_for(
            _prepare_photos(bot, parts), timeout=_ALBUM_DEADLINE
        )
    except (MediaSizeLimitError, TelegramFileDownloadError, asyncio.TimeoutError):
        return TelegramPreparedPhotoAlbum(notice="暂时无法下载这份 Telegram 相册。")


def _preflight(parts: tuple[AlbumPart, ...]) -> str | None:
    if len(parts) < _MIN_PARTS:
        return "没有收到足够的相册照片。"
    if any(p.attachment.kind is not AttachmentKind.PHOTO for p in parts):
        return "暂时只支持纯照片相册。"

    # Exact known sizes are verified by the downloader against metadata and the
    # stream. The whole album shares one download limit before any I/O.
    total = 0
    for part in parts:
        size = part.attachment.size_bytes
        if type(size) is not int or size <= 0:
            return "无法确认相册照片大小。"
        total += size
    max_bytes = platform_capabilities(Platform.TELEGRAM).max_download_bytes
    if max_bytes is None or total > max_bytes:
        return "相册照片总大小超过下载上限。"
    return None


async def _prepare_photos(
    bot: Bot, parts: tuple[AlbumPart, ...]
) -> TelegramPreparedPhotoAlbum:
    downloader = TelegramFileDownload(bot)
    photos = []
    for part in parts:
        attachment = part.attachment
        data = await downloader.download(
            attachment.file_id, size_bytes=attachment.size_bytes
        )
        image = telegram_private_photo_input(
            TelegramPrivateFile(kind=AttachmentKind.PHOTO, data=data)
        )
        if image is None:
            return TelegramPreparedPhotoAlbum(notice="相册中有无法识别的照片。")
        photos.append(TelegramPreparedAlbumPhoto(part.caption, image))
    return TelegramPreparedPhotoAlbum(photos=tuple(photos))
