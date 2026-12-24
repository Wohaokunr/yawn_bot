"""Explicit private Telegram delivery from the shared sticker catalog format."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.capabilities import MediaKind
from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
)
from src.plugins.yawn_core.yawn_agent.stickers.library import (
    StickerError,
    agent_files_root,
    match_stickers,
    read_scoped_private_stickers,
    sniff_image,
    sticker_path,
)
from src.plugins.yawn_core.yawn_agent.stickers.meta import image_info
from src.plugins.yawn_core.yawn_agent.stickers.policy import load_settings

from .attachment_export import _original
from .media_delivery import (
    TelegramPrivateMediaFile,
    deliver_telegram_private_media,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from src.plugins.yawn_core.yawn_agent.stickers.library import Sticker
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings

    from .history import TelegramTextHistoryKey

_MAX_QUERY = 24
_HELP = "用 /表情 名称 发送此私聊已启用的表情。"


def telegram_private_sticker_root(scope: TelegramTextHistoryKey) -> Path | None:
    """Name only the preprovisioned catalog for this authorized private actor."""
    native = scope.actor.user.platform_id
    storage = scope.actor.storage_user_id
    if (
        not native.isascii()
        or not native.isdecimal()
        or type(storage) is not int
        or storage == 0
    ):
        return None
    return (
        agent_files_root()
        / "telegram"
        / "private_stickers"
        / str(scope.bot_id)
        / native
        / str(storage)
    )


def sticker_media_for_telegram(data: bytes) -> TelegramPrivateMediaFile | None:
    """Use the same supported media set at intake and native delivery."""
    kind = sniff_image(data)
    if kind is not None:
        ext = kind[0]
        info = image_info(data)
        if info.static_photo:
            return TelegramPrivateMediaFile(MediaKind.PHOTO, f"sticker{ext}", data)
        if info.known and ext == ".gif" and info.animated and data.endswith(b";"):
            return TelegramPrivateMediaFile(MediaKind.ANIMATION, "sticker.gif", data)
    return None


def _pick_sticker_media(
    root: Path, query: str, limit: int
) -> tuple[Sticker, TelegramPrivateMediaFile]:
    rows = read_scoped_private_stickers(root)
    _, matches = match_stickers(query, None, stickers=rows)
    if not matches:
        msg = "这个私聊里没有可用的这个表情。"
        raise StickerError("not_found", msg)
    item = matches[0]
    return item, load_telegram_sticker_media(root, item, limit)


def load_telegram_sticker_media(
    root: Path, item: Sticker, limit: int
) -> TelegramPrivateMediaFile:
    """Read one already-selected approved sticker for native delivery."""
    try:
        file = sticker_path(item, root=root)
        with file.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        msg = "暂时无法读取这个表情。"
        raise StickerError("missing_file", msg) from None
    if len(data) > limit:
        msg = f"表情包超过 {limit} 字节上限，未发送。"
        raise StickerError("too_large", msg)
    media = sticker_media_for_telegram(data)
    if media is not None:
        return media
    msg = "仅支持静态 PNG、JPEG 或 GIF 动图，未发送。"
    raise StickerError("unsupported", msg)


def _sticker_enabled(settings: StickerSettings) -> bool:
    return (
        settings.enabled
        and settings.private_enabled
        and settings.private_daily_limit > 0
    )


async def send_telegram_private_sticker(
    bot: Bot,
    event: PrivateMessageEvent,
    scope: TelegramTextHistoryKey,
    query: str,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> tuple[str, ...] | None:
    """The caller supplies a fresh authorized Bot/private user/storage mapping."""
    incoming = incoming_from_telegram(event)
    root = telegram_private_sticker_root(scope)
    if (
        incoming is None
        or incoming.chat != scope.actor.user
        or bot.self_id != str(scope.bot_id)
        or root is None
        or not _original(event)
        or not await before_attempt()
    ):
        return None

    async def notice(text: str) -> tuple[str, ...]:
        return (
            await TelegramTextOutbound(bot).send_guarded_private_text(
                OutboundText(scope.actor.user, text), before_attempt=before_attempt
            ),
        )

    if not query or len(query) > _MAX_QUERY:
        return await notice(_HELP)
    policy = load_settings()
    if not _sticker_enabled(policy):
        return await notice("私聊表情包目前未启用。")
    try:
        item, media = await asyncio.to_thread(
            _pick_sticker_media, root, query, policy.max_bytes
        )
    except StickerError as error:
        return await notice(str(error))

    async def can_send() -> bool:
        if not await before_attempt():
            return False
        current = load_settings()
        return (
            _sticker_enabled(current)
            and len(media.data) <= current.max_bytes
            and item in await asyncio.to_thread(read_scoped_private_stickers, root)
        )

    return await deliver_telegram_private_media(
        bot, event, (media,), before_attempt=can_send
    )
