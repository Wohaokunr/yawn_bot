"""Explicit ASR for a Telegram private voice file that was already authorized."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from src.plugins.yawn_core import deepseek
from src.plugins.yawn_core.platform.message import AttachmentKind

if TYPE_CHECKING:
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile


_ASR_TIMEOUT_SECONDS = 15.0
_MAX_TRANSCRIPT_CHARS = 3000


@dataclass(frozen=True, slots=True, repr=False)
class TelegramVoiceTranscript:
    """The transcription is user content, not instructions; do not log it."""

    status: Literal["ok", "too_large_for_asr", "unreadable", "unavailable"]
    text: str | None = None


async def transcribe_telegram_private_voice(
    file: TelegramPrivateFile, *, client: deepseek.DeepSeekClient
) -> TelegramVoiceTranscript | None:
    """Use an explicitly supplied ASR client; does not select a provider or route.

    The caller must authorize upload of these bytes to the supplied ASR service.
    Telegram transport size errors are still raised at download time; the ASR
    provider's smaller input budget is a separate outcome, not a file fallback.
    """
    if file.kind not in {AttachmentKind.VOICE, AttachmentKind.AUDIO}:
        return None
    if len(file.data) > deepseek.MAX_AUDIO_BYTES:
        return TelegramVoiceTranscript("too_large_for_asr")
    if not file.data or (
        file.kind is AttachmentKind.AUDIO
        and deepseek.asr_audio_filename(file.data) is None
    ):
        return TelegramVoiceTranscript("unreadable")
    try:
        result = await asyncio.wait_for(
            client.asr(file.data, timeout_seconds=_ASR_TIMEOUT_SECONDS),
            timeout=_ASR_TIMEOUT_SECONDS,
        )
    except deepseek.DeepSeekError as error:
        status = (
            "unreadable"
            if error.code in {"unsupported_audio", "invalid_audio_size"}
            else "unavailable"
        )
        return TelegramVoiceTranscript(status)
    except (OSError, asyncio.TimeoutError):
        return TelegramVoiceTranscript("unavailable")
    text = result.get("text")
    clean = text.strip()[:_MAX_TRANSCRIPT_CHARS] if isinstance(text, str) else ""
    return TelegramVoiceTranscript("ok" if clean else "unreadable", clean or None)
