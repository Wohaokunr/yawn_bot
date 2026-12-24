"""Explicitly store one original private Telegram document, without executing it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)
from src.plugins.yawn_core.yawn_agent.private.computer import (
    import_scoped_private_document,
)
from src.plugins.yawn_core.yawn_agent.sandbox.client import SandboxError
from src.plugins.yawn_core.yawn_agent.sandbox.inbox import InboxError

from .attachment_export import _original, _quoted_attachment

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from .history import TelegramTextHistoryKey

SANDBOX_INBOX_COMMAND = "/文件入箱"
_HELP = "请回复你自己在本私聊发送的一份原始文件，再发送 /文件入箱。"


async def put_telegram_private_document_in_inbox(
    bot: Bot,
    event: PrivateMessageEvent,
    scope: TelegramTextHistoryKey,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> str | None:
    """Never accept a caller-provided path, message ID, file ID, or destination."""
    incoming = incoming_from_telegram(event)
    if (
        incoming is None
        or incoming.chat != scope.actor.user
        or bot.self_id != str(scope.bot_id)
        or incoming.text.strip() != SANDBOX_INBOX_COMMAND
        or not _original(event)
    ):
        return None
    attachment = _quoted_attachment(event, incoming)
    if attachment is None or attachment.kind is not AttachmentKind.DOCUMENT:
        return _HELP if await before_attempt() is True else None

    file_id = attachment.file_id
    name = attachment.file_name or "document.bin"
    declared_size = attachment.size_bytes

    async def load_bytes() -> bytes:
        return await TelegramFileDownload(bot).download(
            file_id, file_name=name, size_bytes=declared_size
        )

    try:
        stored = await import_scoped_private_document(
            scope,
            name,
            size_bytes=declared_size,
            load_bytes=load_bytes,
            before_attempt=before_attempt,
        )
    except (InboxError, MediaSizeLimitError) as error:
        return str(error)
    except TelegramFileDownloadError:
        return "暂时无法读取这份 Telegram 附件，未放入收件箱。"
    except SandboxError as error:
        return (
            "收件箱里已有同名文件，未覆盖。可改名后重新发送。"
            if error.code == "exists"
            else "虚拟电脑未能确认附件入箱，请稍后再试。"
        )
    return (
        f"已放入你的虚拟电脑收件箱：{stored}。未执行文件或交给模型。"
        if stored
        else None
    )
