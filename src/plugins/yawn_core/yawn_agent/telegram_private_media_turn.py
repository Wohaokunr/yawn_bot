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

from .private_vision import PRIVATE_MEDIA_SCOPE
from .telegram_private_media import prepare_telegram_private_media
from .telegram_private_photo_album import take_telegram_private_photo_album
from .turn_media import caption_media

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.platform.telegram_album import AlbumKey

    from .media_provider import MediaInput

_IMAGE_UNAVAILABLE = "暂时无法识别图片，请改用文字描述。"
_ATTACHMENT_UNAVAILABLE = "暂时无法读取这份 Telegram 附件。"
_MAX_MEDIA_TEXT = 3200


@dataclass(frozen=True, slots=True, repr=False)
class TelegramMediaReply:
    text: str | None = None
    notice: str | None = None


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
    def __init__(self) -> None:
        self._queue = PrivateAlbumQueue()
        self._inflight: set[AlbumKey] = set()

    async def prepare(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        incoming: IncomingMessage,
        still_allowed: Callable[[], Awaitable[bool]],
    ) -> TelegramMediaReply:
        if event.media_group_id is not None:
            return await self._album(bot, event, still_allowed)
        asr_client = (
            deepseek.client()
            if incoming.attachments[0].kind is AttachmentKind.VOICE
            and deepseek.api_key()
            else None
        )
        prepared = await prepare_telegram_private_media(
            bot, event, asr_client=asr_client, can_transcribe=still_allowed
        )
        if prepared is None or prepared.notice:
            return TelegramMediaReply(
                notice=prepared.notice if prepared else _ATTACHMENT_UNAVAILABLE
            )
        if prepared.image is not None:
            if not await still_allowed():
                return TelegramMediaReply()
            description = await _caption(prepared.image)
            if not description:
                return TelegramMediaReply(notice=_IMAGE_UNAVAILABLE)
            return _turn_text(incoming.text, description)
        return (
            _turn_text(incoming.text, prepared.text)
            if prepared.text
            else TelegramMediaReply(notice=_ATTACHMENT_UNAVAILABLE)
        )

    async def _album(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        still_allowed: Callable[[], Awaitable[bool]],
    ) -> TelegramMediaReply:
        item = telegram_private_album_input(bot, event)
        if item is None or not self._queue.add(item) or item.key in self._inflight:
            return TelegramMediaReply()
        self._inflight.add(item.key)
        try:
            await asyncio.sleep(ALBUM_WINDOW_SECONDS)
            if not await still_allowed():
                return TelegramMediaReply()
            album = await take_telegram_private_photo_album(bot, self._queue, item.key)
            if album is None or album.notice is not None:
                return TelegramMediaReply(
                    notice=album.notice if album else _ATTACHMENT_UNAVAILABLE
                )
            descriptions = []
            for part in album.photos:
                if not await still_allowed():
                    return TelegramMediaReply()
                description = await _caption(part.image)
                if description:
                    descriptions.append(
                        f"{part.caption.strip()[:150]}\n{description[:500]}".strip()
                    )
            if descriptions:
                return _turn_text("", "\n\n".join(descriptions))
            return TelegramMediaReply(notice=_IMAGE_UNAVAILABLE)
        finally:
            self._inflight.discard(item.key)
