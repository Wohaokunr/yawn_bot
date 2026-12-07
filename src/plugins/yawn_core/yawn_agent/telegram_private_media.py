"""Compose Telegram private media processors without registering a handler."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    check_media_download,
)
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_file import TelegramFileDownloadError
from src.plugins.yawn_core.platform.telegram_private_file import (
    download_telegram_private_file,
    telegram_private_file_attachment,
)
from src.plugins.yawn_core.platform.telegram_visual_fallback import (
    telegram_private_visual_fallbacks,
)

from .telegram_private_document import read_telegram_private_document
from .telegram_private_photo import (
    telegram_private_animation_input,
    telegram_private_photo_input,
)
from .telegram_private_sticker import telegram_private_sticker_input
from .telegram_private_voice import transcribe_telegram_private_voice

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import Event

    from src.plugins.yawn_core.deepseek import DeepSeekClient
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile

    from .media_provider import MediaInput


_DOCUMENT_NOTICE = {
    "unsupported": "暂不支持直接读取这种文档格式。",
    "too_large_for_excerpt": "文件超过 5 MiB，无法提取文字摘录。",
    "unreadable": "这份文档没有提取到文字。",
}
_UNSUPPORTED_PLAYBACK_NOTICE = {
    AttachmentKind.AUDIO: "这种音频格式不支持转写，可改发 WAV、Ogg Opus 或语音消息。",
    AttachmentKind.VIDEO: "暂不支持理解视频内容；可改发截图或文字。",
}
_VOICE_UNAVAILABLE = "语音转写暂不可用。"
_VOICE_NOTICE = {
    "too_large_for_asr": "语音超过转写服务的 8 MiB 上限，未转写。",
    "unreadable": "未能识别这条语音。",
    "unavailable": _VOICE_UNAVAILABLE,
}


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPreparedMedia:
    """One prepared input; notices and untrusted attachment content stay separate."""

    kind: AttachmentKind
    text: str | None = None
    image: MediaInput | None = None
    notice: str | None = None


async def prepare_telegram_private_media(
    bot: Bot,
    event: Event,
    *,
    asr_client: DeepSeekClient | None = None,
    can_transcribe: Callable[[], Awaitable[bool]] | None = None,
) -> TelegramPreparedMedia | None:
    """Explicitly prepare an already-authorized private attachment.

    Only pass an ASR client when forwarding this user's voice is authorized.
    No client means no voice download or ASR request. This helper does not
    authorize access, invoke a chat model, log content, reply, or store history.
    Any notice must be sent as plain text, not interpolated into instructions.
    """
    attachment = telegram_private_file_attachment(event)
    if attachment is None:
        return _prepare_without_download(event)
    kind = attachment.kind
    try:
        if attachment.size_bytes is not None:
            check_media_download(
                Platform.TELEGRAM,
                file_name=attachment.file_name,
                size_bytes=attachment.size_bytes,
            )
        return await _prepare(bot, event, kind, asr_client, can_transcribe)
    except MediaSizeLimitError as error:
        return TelegramPreparedMedia(kind, notice=str(error))
    except TelegramFileDownloadError:
        return TelegramPreparedMedia(kind, notice="暂时无法下载这份 Telegram 附件。")


def _prepare_without_download(event: Event) -> TelegramPreparedMedia | None:
    if not isinstance(event, PrivateMessageEvent) or event.media_group_id is not None:
        return None
    incoming = incoming_with_attachments_from_telegram(event)
    if incoming is None or len(incoming.attachments) != 1:
        return None
    (attachment,) = incoming.attachments
    notice = _UNSUPPORTED_PLAYBACK_NOTICE.get(attachment.kind)
    if notice is None and attachment.kind not in {
        AttachmentKind.STICKER,
        AttachmentKind.ANIMATION,
    }:
        return None
    # Keep the size notice separate, without fetching unsupported content.
    try:
        if attachment.size_bytes is not None:
            check_media_download(
                Platform.TELEGRAM,
                file_name=attachment.file_name,
                size_bytes=attachment.size_bytes,
            )
    except MediaSizeLimitError as error:
        return TelegramPreparedMedia(attachment.kind, notice=str(error))
    if notice is None:
        (notice,) = telegram_private_visual_fallbacks(
            incoming, unresolved_positions=frozenset({0})
        )
    return TelegramPreparedMedia(attachment.kind, notice=notice)


async def _prepare(
    bot: Bot,
    event: Event,
    kind: AttachmentKind,
    asr_client: DeepSeekClient | None,
    can_transcribe: Callable[[], Awaitable[bool]] | None,
) -> TelegramPreparedMedia | None:
    if kind is AttachmentKind.DOCUMENT:
        document = await read_telegram_private_document(bot, event)
        if document is None:
            return None
        return TelegramPreparedMedia(
            kind, text=document.text, notice=_DOCUMENT_NOTICE.get(document.status)
        )
    if kind in {AttachmentKind.VOICE, AttachmentKind.AUDIO} and asr_client is None:
        return TelegramPreparedMedia(kind, notice=_VOICE_UNAVAILABLE)
    file = await download_telegram_private_file(bot, event)
    if file is None:
        return None
    if kind in {AttachmentKind.PHOTO, AttachmentKind.STICKER, AttachmentKind.ANIMATION}:
        return _prepare_image(file, event)
    voice = (
        await transcribe_telegram_private_voice(file, client=asr_client)
        if asr_client is not None and (can_transcribe is None or await can_transcribe())
        else None
    )
    return (
        None
        if voice is None
        else TelegramPreparedMedia(
            kind, text=voice.text, notice=_VOICE_NOTICE.get(voice.status)
        )
    )


def _prepare_image(
    file: TelegramPrivateFile, event: Event
) -> TelegramPreparedMedia | None:
    if file.kind in {AttachmentKind.STICKER, AttachmentKind.ANIMATION}:
        image = (
            telegram_private_sticker_input(file)
            if file.kind is AttachmentKind.STICKER
            else telegram_private_animation_input(file)
        )
        return (
            TelegramPreparedMedia(file.kind, image=image)
            if image is not None
            else _prepare_without_download(event)
        )
    image = telegram_private_photo_input(file)
    return TelegramPreparedMedia(
        file.kind,
        image=image,
        notice=None if image is not None else "未能识别这张照片。",
    )
