"""Explicit outbound commands for the current, already-authorized private reply."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.plugins.yawn_core import deepseek
from src.plugins.yawn_core.deepseek import MAX_TTS_CHARS
from src.plugins.yawn_core.metrics import record_telegram_outbound
from src.plugins.yawn_core.platform.capabilities import MediaKind
from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound

from .deepseek_turn import synthesize
from .telegram_generated_voice_delivery import deliver_telegram_generated_voice
from .telegram_private_media_delivery import (
    TelegramPrivateMediaFile,
    deliver_telegram_private_media,
)
from .telegram_private_sticker_send import send_telegram_private_sticker

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from .telegram_private_history import TelegramTextHistoryKey


VOICE_COMMAND = "/语音"
EXPORT_COMMAND = "/导出回复"
ATTACHMENT_COMMAND = "/发回附件"
ALBUM_COMMAND = "/发回相册"
STICKER_COMMAND = "/表情"


def parse_outbound_command(text: str) -> tuple[str, str] | None:
    name, _, arg = text.partition(" ")
    if name in {VOICE_COMMAND, STICKER_COMMAND} or (
        name in {EXPORT_COMMAND, ATTACHMENT_COMMAND, ALBUM_COMMAND} and not arg
    ):
        return name, arg.strip()
    return None


async def send_private_reply_output(  # noqa: C901, PLR0911, PLR0913 - explicit command dispatcher
    bot: Bot,
    event: PrivateMessageEvent,
    scope: TelegramTextHistoryKey,
    command: tuple[str, str],
    previous_reply: str,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> tuple[str, ...] | None:
    async def notice(text: str) -> tuple[str, ...]:
        return (
            await TelegramTextOutbound(bot).send_guarded_private_text(
                OutboundText(scope.actor.user, text), before_attempt=before_attempt
            ),
        )

    name, argument = command
    if name == STICKER_COMMAND:
        return await send_telegram_private_sticker(
            bot, event, scope, argument, before_attempt=before_attempt
        )
    if name == ATTACHMENT_COMMAND:
        from .telegram_private_attachment_export import (
            TelegramAttachmentExportNotice,
            export_telegram_private_attachment,
        )

        try:
            return await export_telegram_private_attachment(
                bot, event, before_attempt=before_attempt
            )
        except TelegramAttachmentExportNotice as error:
            return await notice(str(error))
    if name == EXPORT_COMMAND:
        warning = "没有可导出的近期文字回复。"
        if previous_reply:
            try:
                return await deliver_telegram_private_media(
                    bot,
                    event,
                    (
                        TelegramPrivateMediaFile(
                            MediaKind.DOCUMENT,
                            "reply.txt",
                            previous_reply.encode("utf-8"),
                        ),
                    ),
                    before_attempt=before_attempt,
                )
            except MediaSizeLimitError as error:
                warning = str(error)
        return await notice(warning)

    if not deepseek.config.deepseek_telegram_tts:
        return await notice("Telegram 私聊语音生成未开启。")

    text = argument or previous_reply
    warning = f"请用 /语音 加上要朗读的文字（最多 {MAX_TTS_CHARS} 字）。"
    if text and len(text) <= MAX_TTS_CHARS:
        wav = await synthesize(text)
        if wav is not None:
            return await deliver_telegram_generated_voice(
                bot, event, wav, before_attempt=before_attempt
            )
        record_telegram_outbound("tts_to_notice")
        warning = "语音生成暂不可用，未发送附件。"
    return await notice(warning)
