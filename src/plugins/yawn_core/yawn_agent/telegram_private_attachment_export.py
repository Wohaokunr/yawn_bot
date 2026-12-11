"""Return one explicitly quoted, user-owned attachment to its original private chat."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.capabilities import MediaKind
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    OutboundMediaItem,
    OutboundMediaPlan,
    check_media_download,
)
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)

from .telegram_private_media_delivery import (
    TelegramPrivateMediaFile,
    deliver_telegram_private_media,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import Event, GroupMessageEvent

    from src.plugins.yawn_core.platform.message import Attachment, IncomingMessage


class TelegramAttachmentExportNotice(ValueError):  # noqa: N818 - user-facing notice
    """Safe for the command layer to display after checking authorization."""


_TYPES = {
    AttachmentKind.PHOTO: (MediaKind.PHOTO, "photo.jpg"),
    AttachmentKind.DOCUMENT: (MediaKind.DOCUMENT, "document.bin"),
    AttachmentKind.ANIMATION: (MediaKind.ANIMATION, "animation"),
    AttachmentKind.VIDEO: (MediaKind.VIDEO, "video.mp4"),
}
_HELP = "请回复你自己在本私聊发的原始照片、文件、动画或视频，再发送 /发回附件。"


def _original(event: PrivateMessageEvent | GroupMessageEvent) -> bool:
    # The SDK leaves modern forward_origin (and business messages) on nested
    # MessageEvent as extra fields, not as a native Update on the reply.
    return not event.has_protected_content and not any(
        getattr(event, key, None) is not None
        for key in (
            "forward_origin",
            "forward_date",
            "forward_from",
            "forward_from_chat",
            "forward_from_message_id",
            "forward_sender_name",
            "forward_signature",
            "via_bot",
            "sender_chat",
            "business_connection_id",
        )
    )


def _quoted_attachment(
    event: PrivateMessageEvent,
    incoming: IncomingMessage,
    *,
    include_stickers: bool = False,
) -> Attachment | None:
    quoted = event.reply_to_message
    if (
        not isinstance(quoted, PrivateMessageEvent)
        or not 0 < quoted.message_id < event.message_id
        or not _original(quoted)
    ):
        return None
    source = incoming_with_attachments_from_telegram(quoted)
    if (
        source is None
        or source.forwarded
        or source.chat != incoming.chat
        or source.sender != incoming.sender
        or len(source.attachments) != 1
    ):
        return None
    (attachment,) = source.attachments
    if attachment.kind in _TYPES or (
        include_stickers and attachment.kind is AttachmentKind.STICKER
    ):
        return attachment
    return None


async def export_telegram_private_attachment(
    bot: Bot, event: Event, *, before_attempt: Callable[[], Awaitable[bool]]
) -> tuple[str, ...] | None:
    """The caller dispatches the command; neither text nor captions supply a file ID."""
    if not isinstance(event, PrivateMessageEvent) or not _original(event):
        return None
    incoming = incoming_with_attachments_from_telegram(event)
    if incoming is None or incoming.forwarded or await before_attempt() is not True:
        return None
    attachment = _quoted_attachment(event, incoming)
    if attachment is None:
        raise TelegramAttachmentExportNotice(_HELP)
    kind, default_name = _TYPES[attachment.kind]
    name = attachment.file_name or default_name
    size = attachment.size_bytes
    try:
        if size is not None:
            # Report the first limit in the actual download/re-upload path.
            check_media_download(incoming.platform, file_name=name, size_bytes=size)
            OutboundMediaPlan(incoming.chat, (OutboundMediaItem(kind, name, size),))
        data = await TelegramFileDownload(bot).download(
            attachment.file_id, file_name=name, size_bytes=size
        )
        if not data:
            msg = "这份附件是空的，无法发回。"
            raise TelegramAttachmentExportNotice(msg)
        return await deliver_telegram_private_media(
            bot,
            event,
            (TelegramPrivateMediaFile(kind, name, data),),
            before_attempt=before_attempt,
        )
    except MediaSizeLimitError as exc:
        raise TelegramAttachmentExportNotice(str(exc)) from None
    except TelegramFileDownloadError:
        msg = "暂时无法读取这份 Telegram 附件，请稍后重试。"
        raise TelegramAttachmentExportNotice(msg) from None
    except TelegramOutboundAuthorizationError:
        return None
