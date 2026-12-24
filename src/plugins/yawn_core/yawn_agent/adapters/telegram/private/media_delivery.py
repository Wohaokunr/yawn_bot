"""Explicit Telegram private delivery of already-materialized media bytes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.capabilities import MediaKind
from src.plugins.yawn_core.platform.outbound import OutboundMediaItem, OutboundMediaPlan
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import Event


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivateMediaFile:
    """A display label and immutable bytes, not a file path or URL to retrieve."""

    kind: MediaKind
    name: str
    data: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.kind, MediaKind) or not isinstance(self.name, str):
            msg = "需要已声明的附件种类与文件名。"
            raise TypeError(msg)
        if self.kind is MediaKind.VOICE:
            msg = "语音必须通过私聊原生语音入口发送。"
            raise ValueError(msg)
        if type(self.data) is not bytes:
            msg = "媒体发送只接受不可变字节，不读取路径或链接。"
            raise TypeError(msg)


async def deliver_telegram_private_media(
    bot: Bot,
    event: Event,
    files: tuple[TelegramPrivateMediaFile, ...],
    *,
    before_attempt: Callable[[], Awaitable[bool]] | None = None,
) -> tuple[str, ...] | None:
    """Send using the receiving bot to the same already-authorized private chat.

    All sizes and album combinations are checked before any request. Does not
    authorize access or read media, register a handler, or fall back to files.
    """
    if not isinstance(event, PrivateMessageEvent):
        return None
    incoming = incoming_with_attachments_from_telegram(event)
    if incoming is None or incoming.scope != "private":
        return None
    if type(files) is not tuple or any(
        not isinstance(item, TelegramPrivateMediaFile) for item in files
    ):
        msg = "需要有效的不可变附件列表。"
        raise TypeError(msg)
    plan = OutboundMediaPlan(
        incoming.chat,
        tuple(
            OutboundMediaItem(item.kind, item.name, len(item.data)) for item in files
        ),
    )
    return await TelegramMediaOutbound(bot).send_media(
        plan, tuple(item.data for item in files), before_attempt=before_attempt
    )
