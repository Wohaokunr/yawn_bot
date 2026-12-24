"""Transcode just synthetic PCM; no files from a user, Bot or network."""

from __future__ import annotations

import asyncio
import shutil
import wave
from io import BytesIO
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_platform_identity import platform

__all__ = ["platform"]
_RATE = 16_000


def _wave(width: int = 2) -> bytes:
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, width, _RATE, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00" * (_RATE // 8 * width))
    return output.getvalue()


@pytest.fixture
def converter(platform: Any) -> Any:  # noqa: ARG001 - bootstrap
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        voice_transcode as telegram_voice_transcode,
    )

    return telegram_voice_transcode


@pytest.mark.asyncio
@pytest.mark.parametrize("audio", [b"", b"not audio", _wave(1), _wave()[:-4]])
async def test_rejects_invalid_input_without_starting_ffmpeg(
    converter: Any, monkeypatch: pytest.MonkeyPatch, audio: bytes
) -> None:
    spawn = AsyncMock()
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", spawn)
    assert (await converter.transcode_telegram_pcm_voice(audio)).status == "unsupported"
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_missing_encoder_is_reported(
    converter: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = AsyncMock(side_effect=FileNotFoundError)
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", spawn)
    assert (
        await converter.transcode_telegram_pcm_voice(_wave())
    ).status == "unavailable"


@pytest.mark.asyncio
async def test_timeout_kills_and_drains_child(
    converter: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Child:
        returncode = None

        async def communicate(self, pcm: bytes | None = None) -> tuple[bytes, None]:
            if pcm:
                raise asyncio.TimeoutError
            assert self.returncode is not None
            return b"", None

        def kill(self) -> None:
            self.returncode = -9

    child = Child()
    monkeypatch.setattr(
        converter.asyncio, "create_subprocess_exec", AsyncMock(return_value=child)
    )
    assert (await converter.transcode_telegram_pcm_voice(_wave())).status == "timed_out"
    assert child.returncode == -9  # noqa: PLR2004


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="optional ffmpeg is absent")
async def test_real_ffmpeg_output_passes_voice_gate_and_decodes(converter: Any) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        voice_delivery,
    )

    converted = await converter.transcode_telegram_pcm_voice(_wave())
    assert converted.status == "ok"
    assert (
        converted.audio is not None
        and voice_delivery._has_opus_identification_packet(converted.audio)
    )
    decoder = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "pipe",
        "-f",
        "ogg",
        "-i",
        "pipe:0",
        "-f",
        "s16le",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    pcm, _ = await asyncio.wait_for(decoder.communicate(converted.audio), timeout=5)
    assert decoder.returncode == 0 and pcm
