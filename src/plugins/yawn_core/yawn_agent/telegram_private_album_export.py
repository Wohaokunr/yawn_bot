"""Single-use references for explicitly requested private photo album delivery."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.capabilities import MediaKind, platform_capabilities
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    OutboundMediaItem,
    OutboundMediaPlan,
    check_media_download,
)
from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
from src.plugins.yawn_core.platform.telegram_album_ingress import (
    telegram_private_album_input,
)
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)

from .telegram_private_attachment_export import (
    TelegramAttachmentExportNotice,
    _original,
)
from .telegram_private_media_delivery import (
    TelegramPrivateMediaFile,
    deliver_telegram_private_media,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.identity import ChatIdentity
    from src.plugins.yawn_core.platform.telegram_album import AlbumKey, AlbumPart

    from .telegram_private_history import TelegramTextHistoryKey


_MAX_CANDIDATES = 64
_RETENTION_SECONDS = 30.0
# The current multipart sender holds each photo in memory until the upload.
# This is a local per-album budget, not the Bot API's per-file download limit.
_EXPORT_BUDGET_MIB = 20
_EXPORT_BUDGET_BYTES = _EXPORT_BUDGET_MIB * 1024 * 1024
_HELP = "请在 30 秒内回复你在本私聊发的照片相册中的一张图，再发送 /发回相册。"


@dataclass(frozen=True, slots=True, repr=False)
class _PhotoReference:
    message_id: int
    file_id: str
    size_bytes: int | None


@dataclass(frozen=True, slots=True, repr=False)
class _Candidate:
    owner: TelegramTextHistoryKey
    album: AlbumKey
    photos: tuple[_PhotoReference, ...]
    expires_at: float
    expiry: asyncio.TimerHandle


class TelegramPrivateAlbumExport:
    """Keep at most one fresh batch per chat; no bytes, captions, or persistence."""

    def __init__(self) -> None:
        self._candidates: dict[tuple[int, ChatIdentity], _Candidate] = {}

    def clear_scope(self, bot_id: int, user: ChatIdentity) -> None:
        candidate = self._candidates.pop((bot_id, user), None)
        if candidate is not None:
            candidate.expiry.cancel()

    def retain_authorized_mapping(self, owner: TelegramTextHistoryKey) -> None:
        candidate = self._candidates.get((owner.bot_id, owner.actor.user))
        if candidate is not None and owner != candidate.owner:
            self.clear_scope(owner.bot_id, owner.actor.user)

    def remember(
        self,
        owner: TelegramTextHistoryKey,
        album: AlbumKey,
        parts: tuple[AlbumPart, ...],
    ) -> None:
        bounds = platform_capabilities(Platform.TELEGRAM).album_item_range
        if (
            bounds is None
            or not bounds[0] <= len(parts) <= bounds[1]
            or album.bot_id != owner.bot_id
            or str(album.chat_id) != owner.actor.user.platform_id
            or any(part.attachment.kind is not AttachmentKind.PHOTO for part in parts)
        ):
            return
        user = owner.actor.user
        scope = (owner.bot_id, user)
        old = self._candidates.get(scope)
        if old is not None:
            if old.photos[-1].message_id >= parts[-1].message_id:
                return
            self.clear_scope(*scope)
        elif len(self._candidates) >= _MAX_CANDIDATES:
            return

        refs = tuple(
            _PhotoReference(
                part.message_id, part.attachment.file_id, part.attachment.size_bytes
            )
            for part in parts
        )
        loop = asyncio.get_running_loop()
        expires_at = loop.time() + _RETENTION_SECONDS
        handle = loop.call_at(expires_at, self.clear_scope, *scope)
        self._candidates[scope] = _Candidate(owner, album, refs, expires_at, handle)

    def _take(
        self, bot: Bot, event: PrivateMessageEvent, owner: TelegramTextHistoryKey
    ) -> tuple[_PhotoReference, ...] | None:
        incoming = incoming_from_telegram(event)
        quoted = event.reply_to_message
        if (
            incoming is None
            or incoming.chat != owner.actor.user
            or bot.self_id != str(owner.bot_id)
            or not _original(event)
            or not isinstance(quoted, PrivateMessageEvent)
            or not _original(quoted)
        ):
            return None
        item = telegram_private_album_input(bot, quoted)
        if (
            item is None
            or item.message.sender != owner.actor.user
            or item.message.forwarded
            or item.message.attachments[0].kind is not AttachmentKind.PHOTO
        ):
            return None
        self.retain_authorized_mapping(owner)
        scope = (owner.bot_id, owner.actor.user)
        candidate = self._candidates.get(scope)
        if candidate is None:
            return None
        if asyncio.get_running_loop().time() >= candidate.expires_at:
            self.clear_scope(*scope)
            return None
        if (
            candidate.album != item.key
            or candidate.photos[-1].message_id >= event.message_id
            or not any(
                ref.message_id == quoted.message_id
                and ref.file_id == item.message.attachments[0].file_id
                for ref in candidate.photos
            )
        ):
            return None
        self.clear_scope(*scope)
        return candidate.photos

    async def send(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        owner: TelegramTextHistoryKey,
        *,
        before_attempt: Callable[[], Awaitable[bool]],
    ) -> tuple[str, ...] | None:
        if await before_attempt() is not True:
            return None
        refs = self._take(bot, event, owner)
        if refs is None:
            raise TelegramAttachmentExportNotice(_HELP)
        try:
            items = _photo_plan(owner.actor.user, refs).items
            downloader = TelegramFileDownload(bot)
            files = []
            for ref, item in zip(refs, items, strict=True):
                if await before_attempt() is not True:
                    return None
                data = await downloader.download(
                    ref.file_id, file_name=item.file_name, size_bytes=item.size_bytes
                )
                files.append(TelegramPrivateMediaFile(item.kind, item.file_name, data))
            return await deliver_telegram_private_media(
                bot, event, tuple(files), before_attempt=before_attempt
            )
        except MediaSizeLimitError as error:
            raise TelegramAttachmentExportNotice(str(error)) from None
        except TelegramFileDownloadError:
            msg = "暂时无法读取这份 Telegram 相册，未发回照片。"
            raise TelegramAttachmentExportNotice(msg) from None


def _photo_plan(
    target: ChatIdentity, refs: tuple[_PhotoReference, ...]
) -> OutboundMediaPlan:
    items = []
    for index, ref in enumerate(refs, 1):
        name = f"photo-{index}.jpg"
        size = ref.size_bytes
        if size is None or size <= 0:
            msg = f"无法确认「{name}」的大小，未发回相册。"
            raise TelegramAttachmentExportNotice(msg)
        check_media_download(Platform.TELEGRAM, file_name=name, size_bytes=size)
        items.append(OutboundMediaItem(MediaKind.PHOTO, name, size))
    plan = OutboundMediaPlan(target, tuple(items))
    total = sum(item.size_bytes for item in plan.items)
    if total > _EXPORT_BUDGET_BYTES:
        msg = (
            f"这组 {len(plan.items)} 张照片合计 {total:,} 字节，超过整组发回的"
            f"本地内存上限 {_EXPORT_BUDGET_MIB} MiB（{_EXPORT_BUDGET_BYTES:,} 字节）。"
            "回复其中一张并发送 /发回附件，可单独发回。"
        )
        raise TelegramAttachmentExportNotice(msg)
    return plan
