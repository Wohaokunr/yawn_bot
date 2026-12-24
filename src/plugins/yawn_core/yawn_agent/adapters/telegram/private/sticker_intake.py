"""Explicit collection of a photo or GIF supplied by the private actor."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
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
from src.plugins.yawn_core.yawn_agent.stickers.intake import (
    check_image_shape,
    intake_image,
)
from src.plugins.yawn_core.yawn_agent.stickers.labeler import label_image, vision_ready
from src.plugins.yawn_core.yawn_agent.stickers.library import (
    MAX_NAME_CHARS,
    STATUS_PENDING,
    StickerError,
    clean_name,
    scoped_collection_protected,
    scoped_label_candidate,
    scoped_sticker_intake_ready,
)
from src.plugins.yawn_core.yawn_agent.stickers.policy import load_settings

from .attachment_export import _original, _quoted_attachment
from .sticker_choices import (
    TelegramStickerChoices,
    explicit_vision,
    private_sticker_request,
    safe_fields,
)
from .sticker_send import (
    sticker_media_for_telegram,
    telegram_private_sticker_root,
)
from .sticker_transcode import (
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
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings

    from .history import TelegramTextHistoryKey

COLLECT_STICKER_COMMAND = "/收藏表情"
COLLECTED_NOTICE = "已收藏到你的私聊表情库，待审核，通过后才能发送。"
_HELP = (
    "请回复你在本私聊发的单张原始照片、GIF 动图、静态贴纸、"
    "TGS 矢量贴纸或 WebM 视频贴纸，"
    "发送 /收藏表情 名称。"
    "可在名称后加「| 标签1 标签2」。"
    "也可用 /收藏表情 暂存候选，随后用 /收藏表情 查看候选。"
)
_MAX_LABEL_INPUT = 120
_TOO_LARGE = "附件超过表情库的大小上限，未收藏。"


@dataclass(frozen=True, slots=True)
class _Labels:
    name: str
    tags: str | tuple[str, ...]
    description: str = ""
    index: int | None = None
    vision: bool = False
    from_tool: bool = False


def _labels(text: str) -> _Labels | None:
    command, _, fields = text.strip().partition(" ")
    if command != COLLECT_STICKER_COMMAND:
        request = private_sticker_request(text)
        if not request or request["action"] != "steal":
            return None
        return _Labels(
            name=request.get("name", ""),
            tags=tuple(request.get("tags", ())),
            description=request.get("description", ""),
            index=request.get("index"),
            vision=explicit_vision(text),
            from_tool=True,
        )
    name, _, tags = fields.partition("|")
    if (
        not clean_name(name)
        or len(name.strip()) > MAX_NAME_CHARS
        or len(fields) > _MAX_LABEL_INPUT
        or not fields.isprintable()
    ):
        return None
    return _Labels(name, tags)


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


async def collect_telegram_private_sticker(  # noqa: C901, PLR0911, PLR0912, PLR0915 - explicit download and conversion feedback
    bot: Bot,
    event: PrivateMessageEvent,
    scope: TelegramTextHistoryKey,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
    choices: TelegramStickerChoices | None = None,
) -> str | None:
    """Manual commands never invoke vision. Agent labeling needs explicit consent."""
    incoming = incoming_from_telegram(event)
    if (
        incoming is None
        or incoming.chat != scope.actor.user
        or bot.self_id != str(scope.bot_id)
        or not _original(event)
        or getattr(event, "edit_date", None) is not None
        or not await before_attempt()
    ):
        return None
    labels = _labels(incoming.text)
    if labels is None or (labels.from_tool and choices is None):
        return _HELP
    if labels.index is not None and choices is not None:
        attachment = choices.pick(scope, event, labels.index)
        if attachment is None:
            return "候选已过期、序号不存在或与引用冲突。请先发送 /收藏表情 查看候选。"
    else:
        quoted = event.reply_to_message
        if (
            not isinstance(quoted, PrivateMessageEvent)
            or getattr(quoted, "edit_date", None) is not None
            or quoted.media_group_id is not None
        ):
            return _HELP
        attachment = _quoted_attachment(event, incoming, include_stickers=True)
    if attachment is None or (expected := _expected_media(attachment)) is None:
        return _HELP
    settings = _allowed_settings(scope)
    if settings is None:
        return "这个私聊目前不可收藏表情。"
    if labels.vision and (not settings.ai_label_enabled or not vision_ready()):
        return "识图命名未开启或不可用，请手动提供名称。"
    root = telegram_private_sticker_root(scope)
    if root is None or not await asyncio.to_thread(scoped_sticker_intake_ready, root):
        return "你的私聊表情库尚未准备好。"
    if await asyncio.to_thread(scoped_collection_protected, root):
        return "你已开启本私聊表情保护，未下载或收藏。"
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
    if len(data) > settings.max_bytes:
        return _TOO_LARGE
    media = sticker_media_for_telegram(data)
    if media is None or media.kind is not expected:
        return "只能收藏静态 PNG、JPEG 照片或 GIF 动图，这份未保存。"
    if labels.from_tool:
        try:
            check_image_shape(data, settings)
        except StickerError as exc:
            return str(exc)
    if labels.vision:
        enriched = await _identify(data, root, labels, settings, before_attempt)
        if not isinstance(enriched, _Labels):
            return enriched
        labels = enriched
    if labels.from_tool and not await before_attempt():
        return None
    return await _store_collection(data, root, labels, settings)


async def _identify(  # noqa: PLR0913 - scoped collector and live authorization
    data: bytes,
    root: Path,
    labels: _Labels,
    settings: StickerSettings,
    before_attempt: Callable[[], Awaitable[bool]],
    *,
    collector: str | None = None,
) -> _Labels | str | None:
    if not await asyncio.to_thread(
        scoped_label_candidate, root, data, collector=collector
    ):
        return "表情已有记录或不可收藏，未送识图。"
    if not await before_attempt():
        return None
    # Only this selected image; no prior labels, chat or names from any catalog.
    label = await label_image(data, style=settings.ai_label_style, ephemeral=True)
    if not await before_attempt():
        return None
    if not label.ok or not label.safe:
        return "识图命名未成功或图片不适合，请改为手动标注。"
    name = labels.name or label.name
    tags = labels.tags or label.tags[:6]
    description = labels.description or label.description
    if not name or not safe_fields(name, list(tags), description):
        return "识图标签不适合保存，请手动填写。"
    return replace(labels, name=name, tags=tags, description=description)


async def _store_collection(
    data: bytes,
    root: Path,
    labels: _Labels,
    settings: StickerSettings,
) -> str:
    try:
        result = await intake_image(
            data,
            name=labels.name,
            tags=labels.tags,
            description=labels.description,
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
    if labels.vision:
        return COLLECTED_NOTICE + f"名称：{result.sticker.name}。"
    return COLLECTED_NOTICE
