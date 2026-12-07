"""Explicit collection of a photo or GIF supplied by the private actor."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.capabilities import MediaKind
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)

from .sticker_intake import intake_image
from .sticker_library import (
    MAX_NAME_CHARS,
    STATUS_PENDING,
    StickerError,
    clean_name,
    scoped_sticker_intake_ready,
)
from .sticker_policy import load_settings
from .telegram_private_attachment_export import _original, _quoted_attachment
from .telegram_private_sticker_send import (
    sticker_media_for_telegram,
    telegram_private_sticker_root,
)
from .telegram_private_sticker_transcode import (
    MAX_TELEGRAM_WEBM_STICKER_BYTES,
    MAX_TGS_BYTES,
    tgs_renderer_available,
    transcode_static_sticker,
    transcode_vector_sticker,
    transcode_video_sticker,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import Attachment

    from .sticker_policy import StickerSettings
    from .telegram_private_history import TelegramTextHistoryKey

COLLECT_STICKER_COMMAND = "/收藏表情"
_HELP = (
    "请回复你在本私聊发的单张原始照片、GIF 动图、静态贴纸、"
    "TGS 矢量贴纸或 WebM 视频贴纸，"
    "发送 /收藏表情 名称。"
    "可在名称后加「| 标签1 标签2」。"
)
_MAX_LABEL_INPUT = 120
_TOO_LARGE = "附件超过表情库的大小上限，未收藏。"


def _labels(text: str) -> tuple[str, str] | None:
    command, _, fields = text.strip().partition(" ")
    if command != COLLECT_STICKER_COMMAND:
        return None
    name, _, tags = fields.partition("|")
    if (
        not clean_name(name)
        or len(name.strip()) > MAX_NAME_CHARS
        or len(fields) > _MAX_LABEL_INPUT
        or not fields.isprintable()
    ):
        return None
    return name, tags


def _allowed_settings(scope: TelegramTextHistoryKey) -> StickerSettings | None:
    settings = load_settings()
    if (
        settings.enabled
        and settings.private_enabled
        and settings.collect_mode != "off"
        and scope.actor.storage_user_id not in settings.steal_protected_users
    ):
        return settings
    return None


def _expected_media(attachment: Attachment) -> MediaKind | None:
    if (
        attachment.kind is AttachmentKind.STICKER
        and attachment.sticker_format == "static"
    ):
        return MediaKind.PHOTO
    if attachment.kind is AttachmentKind.STICKER and attachment.sticker_format in {
        "video",
        "animated",
    }:
        return MediaKind.ANIMATION
    if attachment.kind is AttachmentKind.PHOTO:
        return MediaKind.PHOTO
    if attachment.kind in {AttachmentKind.ANIMATION, AttachmentKind.DOCUMENT} and (
        attachment.mime_type == "image/gif"
        or (attachment.file_name or "").lower().endswith(".gif")
    ):
        return MediaKind.ANIMATION
    return None


async def collect_telegram_private_sticker(  # noqa: C901, PLR0911, PLR0912 - explicit download and conversion feedback
    bot: Bot,
    event: PrivateMessageEvent,
    scope: TelegramTextHistoryKey,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> str | None:
    """Reuse the shared intake with manual labels; this route never calls a model."""
    incoming = incoming_from_telegram(event)
    if (
        incoming is None
        or incoming.chat != scope.actor.user
        or bot.self_id != str(scope.bot_id)
        or not _original(event)
        or not await before_attempt()
    ):
        return None
    labels = _labels(incoming.text)
    quoted = event.reply_to_message
    attachment = _quoted_attachment(event, incoming, include_stickers=True)
    if (
        labels is None
        or not isinstance(quoted, PrivateMessageEvent)
        or quoted.media_group_id is not None
        or attachment is None
        or (expected := _expected_media(attachment)) is None
    ):
        return _HELP
    settings = _allowed_settings(scope)
    if settings is None:
        return "这个私聊目前不可收藏表情。"
    root = telegram_private_sticker_root(scope)
    if root is None or not await asyncio.to_thread(scoped_sticker_intake_ready, root):
        return "你的私聊表情库尚未准备好。"
    if attachment.size_bytes is not None and attachment.size_bytes > settings.max_bytes:
        return _TOO_LARGE
    is_video = attachment.sticker_format == "video"
    if is_video and (
        attachment.size_bytes is None
        or not 0 < attachment.size_bytes <= MAX_TELEGRAM_WEBM_STICKER_BYTES
    ):
        return "无法确认视频贴纸大小，或已超过 256 KiB，未收藏。"
    is_vector = attachment.sticker_format == "animated"
    if is_vector:
        if (
            attachment.size_bytes is None
            or not 0 < attachment.size_bytes <= MAX_TGS_BYTES
        ):
            return "无法确认矢量贴纸大小，或已超过 64 KiB，未收藏。"
        if not await tgs_renderer_available():
            return "当前没有启用 TGS 矢量贴纸转换，未下载。"
    if not await before_attempt():
        return None
    default_name = "photo.jpg" if expected is MediaKind.PHOTO else "sticker.gif"
    if attachment.kind is AttachmentKind.STICKER:
        default_name = {"animated": "sticker.tgs", "video": "sticker.webm"}.get(
            attachment.sticker_format or "", "sticker.webp"
        )
    try:
        data = await TelegramFileDownload(bot).download(
            attachment.file_id,
            file_name=attachment.file_name or default_name,
            size_bytes=attachment.size_bytes,
        )
    except (TelegramFileDownloadError, MediaSizeLimitError):
        return "暂时无法读取这个附件，未收藏。"
    if attachment.kind is AttachmentKind.STICKER:
        if len(data) > settings.max_bytes:
            return _TOO_LARGE
        if not await before_attempt():
            return None
        encoder = {
            "animated": transcode_vector_sticker,
            "video": transcode_video_sticker,
        }.get(attachment.sticker_format or "", transcode_static_sticker)
        encoded = await encoder(data)
        if encoded is None:
            return "暂时无法转换这张贴纸，未收藏。"
        data = encoded
    if not await before_attempt():
        return None
    settings = _allowed_settings(scope)
    if settings is None:
        return "这个私聊目前不可收藏表情。"
    return await _store_collection(data, root, labels, settings, expected=expected)


async def _store_collection(
    data: bytes,
    root: Path,
    labels: tuple[str, str],
    settings: StickerSettings,
    *,
    expected: MediaKind,
) -> str:
    if len(data) > settings.max_bytes:
        return _TOO_LARGE
    media = sticker_media_for_telegram(data)
    if media is None or media.kind is not expected:
        return "只能收藏静态 PNG、JPEG 照片或 GIF 动图，这份未保存。"
    name, tags = labels
    try:
        result = await intake_image(
            data,
            name=name,
            tags=tags,
            source="member",
            status=STATUS_PENDING,
            use_ai=False,
            settings=settings,
            private_root=root,
        )
    except StickerError as exc:
        return str(exc)
    except OSError:
        return "暂时无法写入你的私聊表情库。"
    if not result.created:
        return "此表情已在你的私聊表情库里；原状态未改变。"
    return "已收藏到你的私聊表情库，待审核，通过后才能发送。"
