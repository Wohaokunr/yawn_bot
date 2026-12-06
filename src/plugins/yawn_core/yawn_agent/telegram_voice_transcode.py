"""Optional local transcode for generated PCM/WAV to Telegram Ogg/Opus."""

from __future__ import annotations

import asyncio
import wave
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from typing import Literal

from src.plugins.yawn_core.platform.capabilities import MediaKind, platform_capabilities
from src.plugins.yawn_core.platform.identity import Platform

_PCM_SAMPLE_BYTES = 2
_SAMPLE_RATES = frozenset({16_000, 24_000, 44_100, 48_000})
_SECONDS = 15.0


@dataclass(frozen=True, slots=True, repr=False)
class TelegramVoiceConversion:
    status: Literal[
        "ok", "unsupported", "unavailable", "timed_out", "failed", "too_large"
    ]
    audio: bytes | None = None
    size_bytes: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class _PCM:
    audio: bytes
    sample_rate: int
    channels: int


async def transcode_telegram_pcm_voice(wav: bytes) -> TelegramVoiceConversion:
    """Use fixed ffmpeg args and pipes; never accepts paths or URLs.

    Validate the supplied generated waveform first; feed raw bounded samples,
    not an arbitrary media/container description. No existing path calls
    this helper. No retries, size-driven recompression, file writes or sends.
    """
    if type(wav) is not bytes:
        return TelegramVoiceConversion("unsupported")
    limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(MediaKind.VOICE)
    if limit is None or len(wav) > limit:
        return TelegramVoiceConversion("too_large", size_bytes=len(wav))
    source = _read_pcm(wav)
    if source is None:
        return TelegramVoiceConversion("unsupported")
    return await _encode(source, limit)


def _read_pcm(wav: bytes) -> _PCM | None:
    try:
        with wave.open(BytesIO(wav), "rb") as stream:
            rate = stream.getframerate()
            channels = stream.getnchannels()
            frames = stream.getnframes()
            if (
                rate not in _SAMPLE_RATES
                or channels not in {1, 2}
                or stream.getsampwidth() != _PCM_SAMPLE_BYTES
                or stream.getcomptype() != "NONE"
                or not 0 < frames * channels * _PCM_SAMPLE_BYTES <= len(wav)
            ):
                return None
            data = stream.readframes(frames)
            if len(data) != frames * channels * _PCM_SAMPLE_BYTES:
                return None
            return _PCM(data, rate, channels)
    except (wave.Error, EOFError, ValueError):
        return None


async def _encode(source: _PCM, limit: int) -> TelegramVoiceConversion:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "s16le",
            "-ar",
            str(source.sample_rate),
            "-ac",
            str(source.channels),
            "-i",
            "pipe:0",
            "-map_metadata",
            "-1",
            "-vn",
            "-ac",
            "1",
            "-c:a",
            "libopus",
            "-b:a",
            "48k",
            "-vbr",
            "off",
            "-f",
            "ogg",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return TelegramVoiceConversion("unavailable")
    try:
        # The validated input duration and fixed output bitrate bound buffering.
        output, _ = await asyncio.wait_for(
            proc.communicate(source.audio), timeout=_SECONDS
        )
    except asyncio.TimeoutError:
        return TelegramVoiceConversion("timed_out")
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
    if proc.returncode != 0 or not output.startswith(b"OggS"):
        return TelegramVoiceConversion("failed")
    if len(output) > limit:
        return TelegramVoiceConversion("too_large", size_bytes=len(output))
    return TelegramVoiceConversion("ok", output)
