"""Test the scoped voice-to-ASR bridge without sending bytes to a provider."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_file import _event

__all__ = ["platform", "wire"]


@pytest.mark.asyncio
async def test_private_sdk_voice_is_transcribed_without_file_fallback(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.platform.telegram_private_file import (
        download_telegram_private_file,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.voice import (
        transcribe_telegram_private_voice,
    )

    wire.body.parts = [b"OggS", b"OpusHead"]
    voice = await download_telegram_private_file(wire.bot, _event("voice", size=12))
    assert voice is not None
    client = AsyncMock()
    transcript_limit = 3000
    client.asr.return_value = {"text": "  一段语音  " + "字" * transcript_limit}
    result = await transcribe_telegram_private_voice(voice, client=client)
    assert result is not None
    assert result.status == "ok"
    assert result.text is not None and len(result.text) == transcript_limit
    assert result.text.startswith("一段语音")
    assert "一段语音" not in repr(result)
    client.asr.assert_awaited_once_with(b"OggSOpusHead", timeout_seconds=15.0)


@pytest.mark.asyncio
async def test_nonvoice_empty_or_provider_oversize_never_calls_asr(
    platform: Any,  # noqa: ARG001 - plugin setup
) -> None:
    from src.plugins.yawn_core import deepseek
    from src.plugins.yawn_core.platform.message import AttachmentKind
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.voice import (
        transcribe_telegram_private_voice,
    )

    client = AsyncMock()
    for kind, size, status in (
        (AttachmentKind.AUDIO, 10, "unreadable"),
        (AttachmentKind.DOCUMENT, 10, None),
        (AttachmentKind.VOICE, 0, "unreadable"),
        (AttachmentKind.VOICE, deepseek.MAX_AUDIO_BYTES + 1, "too_large_for_asr"),
    ):
        outcome = await transcribe_telegram_private_voice(
            TelegramPrivateFile(kind, b"x" * size), client=client
        )
        assert (outcome.status if outcome else None) == status
        assert outcome is None or outcome.text is None
    client.asr.assert_not_awaited()


@pytest.mark.asyncio
async def test_asr_failures_are_classified_without_echoing_details(
    platform: Any,  # noqa: ARG001 - plugin setup
) -> None:
    from src.plugins.yawn_core import deepseek
    from src.plugins.yawn_core.platform.message import AttachmentKind
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.voice import (
        transcribe_telegram_private_voice,
    )

    client = AsyncMock()
    voice = TelegramPrivateFile(AttachmentKind.VOICE, b"OggSOpusHead")
    for err, status in (
        (deepseek.DeepSeekError("unsupported_audio"), "unreadable"),
        (deepseek.DeepSeekError("sensitive endpoint info"), "unavailable"),
        (OSError("sensitive endpoint info"), "unavailable"),
        (asyncio.TimeoutError(), "unavailable"),
    ):
        client.asr.side_effect = err
        result = await transcribe_telegram_private_voice(voice, client=client)
        assert result is not None and result.status == status and result.text is None
    client.asr.side_effect = None
    client.asr.return_value = {"text": "   "}
    result = await transcribe_telegram_private_voice(voice, client=client)
    assert result is not None and result.status == "unreadable" and result.text is None
