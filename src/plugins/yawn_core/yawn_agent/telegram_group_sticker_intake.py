"""Bind QQ's sticker intake to one explicit Telegram admin request and room."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)
from src.yawn_telegram_media_update import GROUP_STICKER_COLLECTION_REQUEST

from . import sticker_library, sticker_policy
from .sticker_intake import intake_image
from .telegram_group_member import current_group_member
from .telegram_group_stickers import STICKERS, _root
from .telegram_private_attachment_export import _original
from .telegram_private_sticker_intake import _expected_media
from .telegram_private_sticker_send import sticker_media_for_telegram
from .tool_args import ERROR_PERMISSION, ERROR_UPSTREAM, ToolError
from .tool_execution import NativeToolBinding, ToolHandlerResult

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import Attachment, IncomingMessage

    from .tool_execution import ToolExecutionContext

def _source(event: GroupMessageEvent, incoming: IncomingMessage) -> Attachment | None:
    source_event = event.reply_to_message or event
    if (
        not isinstance(source_event, GroupMessageEvent)
        or not _original(source_event)
        or source_event.media_group_id is not None
        or not 0 < source_event.message_id <= event.message_id
        or (source := incoming_with_attachments_from_telegram(source_event)) is None
        or source.forwarded
        or (source.sender, source.chat) != (incoming.sender, incoming.chat)
        or len(source.attachments) != 1
    ):
        return None
    (attachment,) = source.attachments
    # TG sticker packs stay separate: this path ingests only photos/GIF.
    return (
        attachment
        if attachment.sticker_format is None and _expected_media(attachment)
        else None
    )


async def group_sticker_intake_binding(  # noqa: C901, PLR0913 - scoped port
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    *,
    group_id: int,
    request: str,
    allowed: Callable[[], Awaitable[bool]],
    require_context: Callable[[ToolExecutionContext], None],
) -> NativeToolBinding | None:
    match = GROUP_STICKER_COLLECTION_REQUEST.fullmatch(request.strip())
    if (
        match is None
        or not isinstance(event, GroupMessageEvent)
        or not _original(event)
        or getattr(event, "edit_date", None) is not None
        or event.from_.is_bot
        or (attachment := _source(event, incoming)) is None
    ):
        return None
    label = match[1].strip()
    if not label.isprintable() or sticker_library.clean_name(label) != label:
        return None
    room, actor = event.chat.id, event.from_.id
    root = _root(int(bot.self_id), room)
    used = False

    async def authorized() -> bool:
        if os.getenv(STICKERS) != "1" or not await allowed():
            return False
        settings = sticker_policy.effective_settings(group_id)
        if (
            not settings.enabled
            or not settings.group_open(group_id)
            or settings.collect_mode == "off"
            or attachment.size_bytes is None
            or not 0 < attachment.size_bytes <= settings.max_bytes
        ):
            return False
        try:
            member = await current_group_member(bot, room, actor)
        except (TelegramAdapterException, TimeoutError):
            return False
        return (
            member is not None
            and member.status in {"creator", "administrator"}
            and not member.user.is_bot
            and await allowed()
            and os.getenv(STICKERS) == "1"
        )

    async def available() -> bool:
        return (
            not used
            and await authorized()
            and await asyncio.to_thread(
                sticker_library.scoped_sticker_intake_ready, root
            )
        )

    async def execute(
        args: dict[str, Any], context: ToolExecutionContext
    ) -> ToolHandlerResult:
        nonlocal used
        require_context(context)
        if args != {"name": label} or not await available() or used:
            raise ToolError("本轮未授权收藏此表情。", code=ERROR_PERMISSION)
        used = True
        try:
            data = await TelegramFileDownload(bot).download(
                attachment.file_id,
                file_name=attachment.file_name or "sticker",
                size_bytes=attachment.size_bytes,
            )
        except (TelegramFileDownloadError, MediaSizeLimitError):
            raise ToolError(
                "暂时无法读取这张图片，未收藏。", code=ERROR_UPSTREAM
            ) from None
        current = sticker_policy.effective_settings(group_id)
        media = sticker_media_for_telegram(data)
        if (
            len(data) > current.max_bytes
            or media is None
            or media.kind is not _expected_media(attachment)
        ):
            msg = "仅支持上限内的 PNG、JPEG 或 GIF 动图。"
            raise ToolError(msg, code=ERROR_UPSTREAM)
        if not await authorized():
            raise ToolError("本群收藏权限已失效。", code=ERROR_PERMISSION)
        try:
            result = await intake_image(
                data,
                name=label,
                source="member",
                status=sticker_library.STATUS_ACTIVE,
                settings=current,
                use_ai=False,
                private_root=root,
                origin={"via": "telegram_group_collect"},
            )
        except (sticker_library.StickerError, OSError):
            raise ToolError(
                "这张表情不能写入本群表情库。", code=ERROR_UPSTREAM
            ) from None
        return ToolHandlerResult(
            {
                "created": result.created,
                "name": result.sticker.name,
                "reaction_id": result.sticker.sticker_id,
            }
        )

    if not await available():
        return None
    return NativeToolBinding(
        available=available,
        execute=execute,
        fields=frozenset({"name"}),
        options={"name": (label,)},
    )
