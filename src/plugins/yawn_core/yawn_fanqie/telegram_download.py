"""An explicit, bounded direct download of chapters on the official public pages."""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.capabilities import MediaKind, platform_capabilities
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.outbound import OutboundMediaItem, OutboundMediaPlan
from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)

from .commands import _parse_range, config
from .provider import FanqieProvider, FanqieProviderError
from .state import safe_filename
from .text_export import book_header, chapter_block

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

_MAX_CHAPTERS = 10
_MIB = 1024 * 1024
_HELP = (
    "用法：/番茄小说 下载 书籍ID 起始章-结束章，例如「/番茄小说 下载 12345678 1-3」。"
)
_ARGUMENT = re.compile(r"下载\s+(\d{6,32})\s+([0-9]{1,6}-[0-9]{1,6})")


def download_command(argument: str) -> bool:
    return argument.split(maxsplit=1)[:1] == ["下载"]


def _download_enabled() -> bool:
    return os.environ.get("FANQIE_TELEGRAM_DOWNLOAD_ENABLED", "").strip().lower() in {
        "1",
        "true",
    }


async def send_public_chapters(  # noqa: C901, PLR0911 - distinct safe feedback for private users
    bot: Bot,
    event: PrivateMessageEvent,
    argument: str,
    allowed: Callable[[], Awaitable[bool]],
) -> str | None:
    if not _download_enabled():
        return "Telegram 番茄公开章节下载尚未启用。"
    if (args := _ARGUMENT.fullmatch(argument)) is None:
        return _HELP

    async def can_deliver() -> bool:
        return _download_enabled() and await allowed()

    book_id, requested_range = args.groups()
    limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
        MediaKind.DOCUMENT
    )
    size_cap = min(config.fanqie_max_file_bytes, limit or config.fanqie_max_file_bytes)
    try:
        async with FanqieProvider(config) as provider:
            book = await provider.resolve_book_reference(book_id)
            chapters = await provider.list_chapters(book.book_id)
            try:
                start, end = _parse_range(
                    requested_range,
                    len(chapters),
                    min(_MAX_CHAPTERS, config.fanqie_max_chapters),
                )
            except ValueError as exc:
                return str(exc)
            selected = chapters[start - 1 : end]
            if any(chapter.is_locked for chapter in selected):
                return "所选范围含未开放章节。请只选择免费公开的章节。"
            filename = f"{safe_filename(book.title)}-{start}-{end}.txt"
            data = bytearray(book_header(book.title, book.author))
            for chapter in selected:
                if not await can_deliver():
                    return None
                result = await provider.fetch_chapter(
                    chapter.item_id, book_id=book.book_id, public_page_only=True
                )
                block = chapter_block(
                    chapter.index, result.title or chapter.title, result.content
                )
                if (size := len(data) + len(block)) > size_cap:
                    return (
                        f"「{filename}」累计 {size / _MIB:g} MiB，"
                        f"上限 {size_cap / _MIB:g} MiB。请减少章节范围；未压缩或上传。"
                    )
                data.extend(block)
    except (FanqieProviderError, ValueError):
        return "官方阅读页未能提供完整免费正文，未下载或发送。请缩小范围或稍后重试。"
    incoming = incoming_from_telegram(event)
    if incoming is None or incoming.scope != "private":
        return None
    plan = OutboundMediaPlan(
        incoming.chat, (OutboundMediaItem(MediaKind.DOCUMENT, filename, len(data)),)
    )
    try:
        await TelegramMediaOutbound(bot).send_media(
            plan, (bytes(data),), before_attempt=can_deliver
        )
    except TelegramOutboundAuthorizationError:
        return None
    return None
