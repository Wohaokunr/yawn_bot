"""Join the media components with real SDK event shapes and stubbed upstreams."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_file import _event
from test_telegram_private_photo import _png

__all__ = ["platform", "wire"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "payload", "expected"),
    [
        ("document", "一份文档".encode(), "一份文档"),
        ("photo", _png(), None),
        ("voice", b"OggSOpusHead", "一段语音"),
    ],
)
async def test_private_media_preparation_routes_exactly_one_attachment(
    wire: Any, kind: str, payload: bytes, expected: str | None
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    wire.body.parts = [payload]
    voice = AsyncMock()
    voice.asr.return_value = {"text": "一段语音"}
    result = await prepare_telegram_private_media(
        wire.bot, _event(kind, size=len(payload)), asr_client=voice
    )
    assert result is not None and result.kind.value == kind
    assert result.text == expected and result.notice is None
    assert len(wire.metadata_requests) == len(wire.data_requests) == 1
    if kind == "voice":
        voice.asr.assert_awaited_once_with(payload, timeout_seconds=15.0)
    else:
        voice.asr.assert_not_awaited()
    if kind == "photo":
        assert result.image is not None and result.image.data == payload
    else:
        assert result.image is None


@pytest.mark.asyncio
async def test_private_media_preflight_skips_disabled_voice_groups_and_oversize(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    result = await prepare_telegram_private_media(wire.bot, _event("voice"))
    assert result is not None and result.notice == "语音转写暂不可用。"
    oversized = await prepare_telegram_private_media(
        wire.bot, _event("voice", size=21 * 1024 * 1024)
    )
    assert oversized is not None and oversized.notice is not None
    assert "21 MiB" in oversized.notice and "20 MiB" in oversized.notice
    for event in (
        _event("photo", group=True),
        _event("photo", album=True),
    ):
        assert await prepare_telegram_private_media(wire.bot, event) is None
    assert not wire.metadata_requests and not wire.data_requests


@pytest.mark.asyncio
async def test_private_media_download_failure_exposes_only_safe_notice(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    wire.api_error = OSError("private secret and endpoint")
    result = await prepare_telegram_private_media(wire.bot, _event("document"))
    assert result is not None
    assert result.notice == "暂时无法下载这份 Telegram 附件。"
    assert result.image is None and result.text is None


@pytest.mark.asyncio
async def test_private_voice_does_not_transcribe_when_access_changes_during_download(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    voice = AsyncMock()
    access = AsyncMock(return_value=False)
    payload = b"OggSOpusHead"
    wire.body.parts = [payload]
    result = await prepare_telegram_private_media(
        wire.bot,
        _event("voice", size=len(payload)),
        asr_client=voice,
        can_transcribe=access,
    )
    assert result is None
    access.assert_awaited_once()
    voice.asr.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mime", "payload", "downloaded", "transcribed"),
    [
        ("audio/wav", b"RIFF\x10\x00\x00\x00WAVEsynthetic", True, True),
        ("audio/ogg", b"OggSOpusHead", True, True),
        ("audio/wav", b"not speech", True, False),
        ("audio/mpeg", b"ID3", False, False),
    ],
)
async def test_private_native_audio_uses_only_existing_asr_formats(
    wire: Any, *, mime: str, payload: bytes, downloaded: bool, transcribed: bool
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    wire.body.parts = [payload]
    voice = AsyncMock()
    voice.asr.return_value = {"text": "原转写结果"}
    result = await prepare_telegram_private_media(
        wire.bot, _event("audio", size=len(payload), mime=mime), asr_client=voice
    )
    assert result is not None and result.kind.value == "audio"
    assert len(wire.metadata_requests) == len(wire.data_requests) == int(downloaded)
    if transcribed:
        assert result.text == "原转写结果" and result.notice is None
        voice.asr.assert_awaited_once_with(payload, timeout_seconds=15.0)
    else:
        assert result.text is None and result.notice
        voice.asr.assert_not_awaited()
