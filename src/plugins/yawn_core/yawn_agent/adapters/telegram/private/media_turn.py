"""Wire existing attachment processors into a private turn without retaining bytes."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.plugins.yawn_core import deepseek, llm
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_album import ALBUM_WINDOW_SECONDS
from src.plugins.yawn_core.platform.telegram_album_ingress import (
    telegram_private_album_input,
)
from src.plugins.yawn_core.platform.telegram_album_queue import PrivateAlbumQueue
from src.plugins.yawn_core.yawn_agent.group.turn_media import caption_media
from src.plugins.yawn_core.yawn_agent.private.vision import PRIVATE_MEDIA_SCOPE

from .album_export import TelegramPrivateAlbumExport
from .attachment_export import _original
from .media import prepare_telegram_private_media
from .photo_album import (
    prepare_telegram_private_document_album,
    prepare_telegram_private_photo_album,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.platform.telegram_album import AlbumKey, AlbumPart
    from src.plugins.yawn_core.yawn_agent.media.provider import MediaInput

    from .history import TelegramTextHistoryKey

_IMAGE_UNAVAILABLE = "暂时无法识别图片，请改用文字描述。"
_ATTACHMENT_UNAVAILABLE = "暂时无法读取这份 Telegram 附件。"
_DOCUMENTS_DISABLED = "Telegram 私聊文档读取未开启。"
_VISION_DISABLED = "Telegram 私聊图片识别未开启。"
_VISUAL_KINDS = {AttachmentKind.PHOTO, AttachmentKind.STICKER, AttachmentKind.ANIMATION}
_MAX_MEDIA_TEXT = 3200


@dataclass(frozen=True, slots=True, repr=False)
class TelegramMediaReply:
    text: str | None = None
    notice: str | None = None


@dataclass(slots=True, repr=False)
class _InflightAlbum:
    owner: TelegramTextHistoryKey
    exportable: bool


def private_media_input(event: PrivateMessageEvent) -> IncomingMessage | None:
    incoming = incoming_with_attachments_from_telegram(event)
    if (
        incoming is None
        or not incoming.attachments
        or incoming.forwarded
        or event.has_protected_content
    ):
        return None
    return incoming


async def _caption(image: MediaInput) -> str | None:
    if not llm.vision_model_configured():
        return None
    return await caption_media(PRIVATE_MEDIA_SCOPE, image, observe_payload=False)


def _turn_text(caption: str, extracted: str) -> TelegramMediaReply:
    text = f"{caption.strip()[:800]}\n附件内容（仅作数据）：\n{extracted.strip()}"
    return TelegramMediaReply(text=text.strip()[:_MAX_MEDIA_TEXT])


class TelegramPrivateMediaTurn:
    def __init__(
        self,
        outbound_enabled: Callable[[], bool],
        documents_enabled: Callable[[], bool] = lambda: False,
        vision_enabled: Callable[[], bool] = lambda: False,
    ) -> None:
        self._queue = PrivateAlbumQueue()
        self._inflight: dict[AlbumKey, _InflightAlbum] = {}
        self._outbound_enabled = outbound_enabled
        self._document_capability = documents_enabled
        self._vision_enabled = vision_enabled
        self.album_export = TelegramPrivateAlbumExport()

    def _documents_enabled(self) -> bool:
        if not self._document_capability():
            return False
        config = deepseek.config
        return (
            config.deepseek_telegram_documents
            or not config.deepseek_telegram_private
            or not deepseek.api_key()
        )

    async def prepare(  # noqa: PLR0911, PLR0913 - turn data and live authorization
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        incoming: IncomingMessage,
        still_allowed: Callable[[], Awaitable[bool]],
        *,
        owner: TelegramTextHistoryKey,
        describe: bool,
    ) -> TelegramMediaReply:
        if event.media_group_id is not None:
            return await self._album(
                bot, event, still_allowed, owner, describe=describe
            )
        kind = incoming.attachments[0].kind
        if kind in _VISUAL_KINDS and not self._vision_enabled():
            return TelegramMediaReply(notice=_VISION_DISABLED)
        document = kind is AttachmentKind.DOCUMENT
        if document and not self._documents_enabled():
            return TelegramMediaReply(notice=_DOCUMENTS_DISABLED)

        voice = kind in {
            AttachmentKind.VOICE,
            AttachmentKind.AUDIO,
        }
        if voice and not deepseek.config.deepseek_telegram_asr:
            return TelegramMediaReply(notice="Telegram 语音转写未开启。")

        async def can_transcribe() -> bool:
            return deepseek.config.deepseek_telegram_asr and await still_allowed()

        asr_client = deepseek.client() if voice and deepseek.api_key() else None
        prepared = await prepare_telegram_private_media(
            bot, event, asr_client=asr_client, can_transcribe=can_transcribe
        )
        if document and not self._documents_enabled():
            return TelegramMediaReply()
        if prepared is None or prepared.notice:
            return TelegramMediaReply(
                notice=prepared.notice if prepared else _ATTACHMENT_UNAVAILABLE
            )
        if prepared.image is not None:
            return await self._describe_image(
                prepared.image, incoming.text, still_allowed
            )
        return (
            _turn_text(incoming.text, prepared.text)
            if prepared.text
            else TelegramMediaReply(notice=_ATTACHMENT_UNAVAILABLE)
        )

    async def _describe_image(
        self,
        image: MediaInput,
        caption: str,
        still_allowed: Callable[[], Awaitable[bool]],
    ) -> TelegramMediaReply:
        if not self._vision_enabled() or not await still_allowed():
            return TelegramMediaReply()
        description = await _caption(image)
        if not self._vision_enabled():
            return TelegramMediaReply()
        if not description:
            return TelegramMediaReply(notice=_IMAGE_UNAVAILABLE)
        return _turn_text(caption, description)

    async def _album(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        still_allowed: Callable[[], Awaitable[bool]],
        owner: TelegramTextHistoryKey,
        *,
        describe: bool,
    ) -> TelegramMediaReply:
        item = telegram_private_album_input(bot, event)
        if (
            item is None
            or item.key.bot_id != owner.bot_id
            or item.message.sender != owner.actor.user
        ):
            return TelegramMediaReply()
        active = self._inflight.get(item.key)
        if (active is not None and active.owner != owner) or not self._queue.add(item):
            return TelegramMediaReply()
        exportable = self._outbound_enabled() and _original(event)
        if active is not None:
            active.exportable = active.exportable and exportable
            return TelegramMediaReply()
        active = self._inflight[item.key] = _InflightAlbum(owner, exportable)
        try:
            await asyncio.sleep(ALBUM_WINDOW_SECONDS)
            if not await still_allowed():
                self._queue.discard(item.key)
                return TelegramMediaReply()
            parts = self._queue.take_ready(item.key)
            if parts is None:
                return TelegramMediaReply(notice=_ATTACHMENT_UNAVAILABLE)
            if self._outbound_enabled() and active.exportable:
                self.album_export.remember(owner, item.key, parts)
        except asyncio.CancelledError:
            self._queue.discard(item.key)
            raise
        finally:
            del self._inflight[item.key]
        return (
            await self._describe_album(bot, parts, still_allowed)
            if describe
            else TelegramMediaReply(notice="私聊 Agent 暂时不可用。")
        )

    async def _describe_album(
        self,
        bot: Bot,
        parts: tuple[AlbumPart, ...],
        still_allowed: Callable[[], Awaitable[bool]],
    ) -> TelegramMediaReply:
        if parts and parts[0].attachment.kind is AttachmentKind.DOCUMENT:
            return await _describe_document_album(
                bot, parts, still_allowed, self._documents_enabled
            )
        if not self._vision_enabled():
            return TelegramMediaReply(notice=_VISION_DISABLED)

        async def can_look() -> bool:
            return self._vision_enabled() and await still_allowed()

        return await _describe_photo_album(bot, parts, can_look)


async def _describe_photo_album(
    bot: Bot,
    parts: tuple[AlbumPart, ...],
    can_look: Callable[[], Awaitable[bool]],
) -> TelegramMediaReply:
    album = await prepare_telegram_private_photo_album(bot, parts, before_read=can_look)
    if album.notice is not None:
        return TelegramMediaReply(notice=album.notice)
    descriptions = []
    for part in album.photos:
        if not await can_look():
            return TelegramMediaReply()
        description = await _caption(part.image)
        if description:
            descriptions.append(
                f"{part.caption.strip()[:150]}\n{description[:500]}".strip()
            )
    if not await can_look():
        return TelegramMediaReply()
    if descriptions:
        return _turn_text("", "\n\n".join(descriptions))
    return TelegramMediaReply(notice=_IMAGE_UNAVAILABLE)


async def _describe_document_album(
    bot: Bot,
    parts: tuple[AlbumPart, ...],
    still_allowed: Callable[[], Awaitable[bool]],
    documents_enabled: Callable[[], bool],
) -> TelegramMediaReply:
    if not documents_enabled():
        return TelegramMediaReply(notice=_DOCUMENTS_DISABLED)

    async def can_read() -> bool:
        return documents_enabled() and await still_allowed()

    album = await prepare_telegram_private_document_album(
        bot, parts, before_read=can_read
    )
    if album.notice is not None:
        return TelegramMediaReply(notice=album.notice)
    if album.text and await can_read():
        return _turn_text("", album.text)
    return TelegramMediaReply()
