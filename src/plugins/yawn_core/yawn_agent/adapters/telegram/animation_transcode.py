"""Opt-in, pipe-only conversion of generated GIFs to silent H.264 MP4."""

from __future__ import annotations

import asyncio
import struct
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

from src.plugins.yawn_core.platform.capabilities import MediaKind, platform_capabilities
from src.plugins.yawn_core.platform.identity import Platform

_MAX_GENERATED_GIF_BYTES = 8 * 1024 * 1024
_MAX_EDGE = 768
_MAX_FRAMES = 120
_TIMEOUT = 15.0
_HEADER_BYTES = 13
_IMAGE_DESCRIPTOR_BYTES = 9
_IMAGE = 0x2C
_EXTENSION = 0x21
_TRAILER = 0x3B
_COLOR_TABLE_FLAG = 0x80
_COLOR_TABLE_SIZE_MASK = 0x07
_RGB_BYTES = 3
_MIN_LZW_CODE_SIZE = 2
_MAX_LZW_CODE_SIZE = 8


@dataclass(frozen=True, slots=True, repr=False)
class TelegramAnimationConversion:
    status: Literal[
        "ok", "unsupported", "unavailable", "timed_out", "failed", "too_large"
    ]
    video: bytes | None = None
    size_bytes: int | None = None


async def transcode_telegram_generated_gif(gif: bytes) -> TelegramAnimationConversion:
    """Convert a bounded, locally generated GIF once, without resizing to fit.

    This path performs no network access or file writes and sends nothing. It
    is not a decoder for untrusted uploads. Reject over-budget GIFs up front;
    do not truncate their frames or lower quality to fit the upload limit.
    """
    if type(gif) is not bytes:
        return TelegramAnimationConversion("unsupported")
    limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
        MediaKind.ANIMATION
    )
    if limit is None or len(gif) > limit:
        return TelegramAnimationConversion("too_large", size_bytes=len(gif))
    if len(gif) > _MAX_GENERATED_GIF_BYTES or not _bounded_animation(gif):
        return TelegramAnimationConversion("unsupported")
    return await _encode(gif, limit)


def _table_bytes(flags: int) -> int:
    if flags & _COLOR_TABLE_FLAG:
        return _RGB_BYTES * (2 << (flags & _COLOR_TABLE_SIZE_MASK))
    return 0


def _after_sub_blocks(data: bytes, pos: int) -> int:
    while pos < len(data):
        count = data[pos]
        pos += 1
        if not count:
            return pos
        pos += count
    return -1


def _after_frame(data: bytes, pos: int, canvas: tuple[int, int]) -> int:
    if pos + _IMAGE_DESCRIPTOR_BYTES > len(data):
        return -1
    x, y, width, height, flags = struct.unpack_from("<HHHHB", data, pos)
    if width == 0 or height == 0 or x + width > canvas[0] or y + height > canvas[1]:
        return -1
    pos += _IMAGE_DESCRIPTOR_BYTES + _table_bytes(flags)
    if pos >= len(data) or not _MIN_LZW_CODE_SIZE <= data[pos] <= _MAX_LZW_CODE_SIZE:
        return -1
    return _after_sub_blocks(data, pos + 1)


def _bounded_animation(data: bytes) -> bool:
    """Measure work from GIF blocks without decoding image data."""
    if len(data) < _HEADER_BYTES or not data.startswith((b"GIF87a", b"GIF89a")):
        return False
    width, height, flags = struct.unpack_from("<HHB", data, 6)
    if not (0 < width <= _MAX_EDGE and 0 < height <= _MAX_EDGE):
        return False
    pos = _HEADER_BYTES + _table_bytes(flags)
    frames = 0
    while 0 <= pos < len(data):
        token = data[pos]
        pos += 1
        if token == _TRAILER:
            return frames > 1 and pos == len(data)
        if token == _EXTENSION:
            pos = _after_sub_blocks(data, pos + 1)  # Skip the extension label.
        elif token == _IMAGE and frames < _MAX_FRAMES:
            frames += 1
            pos = _after_frame(data, pos, (width, height))
        else:
            break
    return False


async def _encode(gif: bytes, limit: int) -> TelegramAnimationConversion:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "gif",
            "-ignore_loop",
            "1",
            "-i",
            "pipe:0",
            "-map",
            "0:v:0",
            "-map_metadata",
            "-1",
            "-an",
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-fps_mode",
            "vfr",
            "-threads",
            "2",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return TelegramAnimationConversion("unavailable")
    try:
        output, _ = await asyncio.wait_for(proc.communicate(gif), timeout=_TIMEOUT)
    except asyncio.TimeoutError:
        return TelegramAnimationConversion("timed_out")
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
    if proc.returncode != 0 or output[4:8] != b"ftyp":
        return TelegramAnimationConversion("failed")
    if len(output) > limit:
        return TelegramAnimationConversion("too_large", size_bytes=len(output))
    return TelegramAnimationConversion("ok", output)
