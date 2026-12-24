"""Generated fixtures and optional real ffmpeg; no Telegram traffic or files."""

import asyncio
import json
import shutil
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_platform_identity import platform

__all__ = ["platform"]

# Minimal two-frame 1x1 GIF, with separately timed opaque palette pixels.
_HEADER = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
_IMAGE = b"\x2c\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02"
_BLACK = b"\x21\xf9\x04\x00\x0a\x00\x00\x00" + _IMAGE + b"\x44\x01\x00"
_WHITE = b"\x21\xf9\x04\x00\x14\x00\x00\x00" + _IMAGE + b"\x4c\x01\x00"
_GIF = _HEADER + _BLACK + _WHITE + b";"


@pytest.fixture
def animation(platform: Any) -> Any:  # noqa: ARG001 - bootstrap
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        animation_transcode as telegram_animation_transcode,
    )

    return telegram_animation_transcode


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "gif",
    [
        b"",
        _GIF[:-1],
        _GIF + b"trailing",
        _HEADER + _BLACK + b";",
        _HEADER + _BLACK * 121 + b";",
        _HEADER[:6] + b"\xff\xff" + _GIF[8:],
        _GIF.replace(_IMAGE, _IMAGE[:5] + b"\x02" + _IMAGE[6:]),
        _GIF + b"\x00" * (8 * 1024 * 1024),
    ],
    ids=[
        "empty",
        "truncated",
        "trailing",
        "one-frame",
        "frames",
        "size",
        "bounds",
        "bytes",
    ],
)
async def test_invalid_or_over_budget_gif_never_spawns_encoder(
    animation: Any, monkeypatch: pytest.MonkeyPatch, gif: bytes
) -> None:
    spawn = AsyncMock()
    monkeypatch.setattr(animation.asyncio, "create_subprocess_exec", spawn)
    assert (
        await animation.transcode_telegram_generated_gif(gif)
    ).status == "unsupported"
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_platform_limit_rejects_input_or_output_without_reencoding(
    animation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.platform import capabilities

    original = capabilities._TELEGRAM
    limit = len(_GIF)
    monkeypatch.setattr(
        capabilities, "_TELEGRAM", replace(original, max_other_upload_bytes=limit)
    )
    encoded = b"\x00\x00\x00\x18ftyp" + b"0" * limit
    spawn = AsyncMock(
        return_value=type(
            "Encoder",
            (),
            {"returncode": 0, "communicate": AsyncMock(return_value=(encoded, None))},
        )()
    )
    monkeypatch.setattr(animation.asyncio, "create_subprocess_exec", spawn)
    raw = await animation.transcode_telegram_generated_gif(_GIF + b"x")
    assert raw.status == "too_large" and raw.size_bytes == limit + 1
    spawn.assert_not_called()
    result = await animation.transcode_telegram_generated_gif(_GIF)
    assert (
        result.status == "too_large"
        and result.size_bytes == len(encoded)
        and result.video is None
    )
    spawn.assert_awaited_once()


@pytest.mark.asyncio
async def test_optional_encoder_missing_and_timeout(
    animation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = AsyncMock(side_effect=FileNotFoundError)
    monkeypatch.setattr(animation.asyncio, "create_subprocess_exec", spawn)
    assert (
        await animation.transcode_telegram_generated_gif(_GIF)
    ).status == "unavailable"

    class Child:
        returncode = None

        async def communicate(self, source: bytes | None = None) -> tuple[bytes, None]:
            if source:
                raise asyncio.TimeoutError
            assert self.returncode is not None
            return b"", None

        def kill(self) -> None:
            self.returncode = -1

    child = Child()
    monkeypatch.setattr(
        animation.asyncio, "create_subprocess_exec", AsyncMock(return_value=child)
    )
    assert (
        await animation.transcode_telegram_generated_gif(_GIF)
    ).status == "timed_out"


@pytest.mark.asyncio
@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="optional ffmpeg/ffprobe absent",
)
async def test_real_encoder_output_is_decodable_h264_and_preserves_two_frames(
    animation: Any,
) -> None:
    result = await animation.transcode_telegram_generated_gif(_GIF)
    assert result.status == "ok" and result.video
    probe = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-count_frames",
        "-show_entries",
        "stream=codec_name,codec_type,nb_read_frames,pix_fmt",
        "-of",
        "json",
        "-i",
        "pipe:0",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    raw, _ = await asyncio.wait_for(probe.communicate(result.video), timeout=5)
    assert probe.returncode == 0
    assert json.loads(raw)["streams"] == [
        {
            "codec_name": "h264",
            "codec_type": "video",
            "pix_fmt": "yuv420p",
            "nb_read_frames": "2",
        }
    ]
