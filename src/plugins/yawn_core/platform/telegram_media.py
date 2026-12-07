"""Telegram uploads of verified in-memory bytes. Not wired into commands or dispatch."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.model import (
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

from .capabilities import MediaKind
from .identity import IdentityKind, Platform
from .outbound import OutboundMediaItem, OutboundMediaPlan

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .identity import ChatIdentity

_ALBUM_TYPES = {
    MediaKind.PHOTO: InputMediaPhoto,
    MediaKind.VIDEO: InputMediaVideo,
    MediaKind.DOCUMENT: InputMediaDocument,
}
_MAX_CHAT_ID = (1 << 52) - 1


def _chat_id(target: ChatIdentity) -> int:
    if target.platform is not Platform.TELEGRAM:
        msg = "Telegram Bot 只允许发送到 Telegram 目标"
        raise ValueError(msg)
    raw = target.platform_id
    digits = raw.removeprefix("-") if target.kind is IdentityKind.GROUP else raw
    if (
        (target.kind is IdentityKind.GROUP and not raw.startswith("-"))
        or not 1 <= len(digits) <= len(str(_MAX_CHAT_ID))
        or not digits.isascii()
        or not digits.isdecimal()
        or digits.startswith("0")
        or int(digits) > _MAX_CHAT_ID
    ):
        msg = "Telegram 目标 ID 格式与会话类型不匹配"
        raise ValueError(msg)
    return int(raw)


def _file(index: int, item: OutboundMediaItem, body: bytes) -> tuple[str, bytes]:
    # The pinned SDK uses the filename as both multipart field name and filename.
    # Prefix each part to avoid duplicate labels or collisions with 'chat_id'/'media'.
    label = "".join(c if c.isalnum() or c in "._-" else "_" for c in item.file_name)
    return f"upload{index}_{label}", body


def _message_id(response: object, chat_id: int) -> str:
    if (
        not isinstance(response, Message)
        or response.chat.id != chat_id
        or response.message_id <= 0
    ):
        msg = "Telegram 未返回有效的消息 ID"
        raise ValueError(msg)
    return str(response.message_id)


class TelegramMediaOutbound:
    """Send on one Telegram bot, with pacing owned by the application adapter."""

    def __init__(self, bot: Bot) -> None:
        if not isinstance(bot, Bot):
            msg = "需要显式指定 Telegram Bot"
            raise TypeError(msg)
        self._bot = bot

    async def send_media(
        self,
        plan: OutboundMediaPlan,
        contents: tuple[bytes, ...],
        *,
        before_attempt: Callable[[], Awaitable[bool]] | None = None,
    ) -> tuple[str, ...]:
        """Require one immutable byte string per descriptor, in the given order."""
        chat_id = _chat_id(plan.target)
        guard = {}
        if before_attempt is not None:
            from src.yawn_telegram_adapter import Adapter

            if chat_id <= 0 or not isinstance(self._bot.adapter, Adapter):
                msg = "受控媒体只能通过本应用适配器发往私聊"
                raise ValueError(msg)
            guard["_yawn_private_media_authorization"] = before_attempt
        if type(contents) is not tuple or any(
            type(body) is not bytes for body in contents
        ):
            msg = "仅接受按附件顺序排列的不可变字节串"
            raise TypeError(msg)
        if len(contents) != len(plan.items):
            msg = "附件数量与发送计划不一致"
            raise ValueError(msg)
        pairs = tuple(zip(plan.items, contents, strict=True))
        # Reapply both per-kind limits and album rules to actual sizes *before*
        # the SDK can build a request. Never trust upstream length metadata.
        verified = OutboundMediaPlan(
            plan.target,
            tuple(OutboundMediaItem(i.kind, i.file_name, len(b)) for i, b in pairs),
        )
        if verified.items != plan.items or any(not body for body in contents):
            msg = "附件内容为空或实际大小与发送计划不一致"
            raise ValueError(msg)
        if len(pairs) == 1:
            item, body = pairs[0]
            field = item.kind.value
            response = await self._bot.call_api(
                f"send_{field}",
                chat_id=chat_id,
                **{field: _file(0, item, body)},
                **guard,
            )
            return (_message_id(response, chat_id),)
        media = [
            _ALBUM_TYPES[item.kind](media=_file(index, item, body))
            for index, (item, body) in enumerate(pairs)
        ]
        response = await self._bot.call_api(
            "send_media_group", chat_id=chat_id, media=media, **guard
        )
        if not isinstance(response, list) or len(response) != len(pairs):
            msg = "Telegram 未确认相册的所有消息"
            raise ValueError(msg)
        return tuple(_message_id(result, chat_id) for result in response)
