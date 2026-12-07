"""Convert a bounded static Telegram sticker to a photograph-compatible PNG."""

from __future__ import annotations

import asyncio
from contextlib import suppress

from .sticker_meta import image_info

_MIN_CONTAINER_BYTES = 30
_MAX_INPUT = 1024 * 1024
_MAX_EDGE = 512
_MAX_OUTPUT = 2 * 1024 * 1024
_ANIMATION_FLAG = 0x02


def _static_webp(data: bytes) -> bool:
    if not (
        _MIN_CONTAINER_BYTES <= len(data) <= _MAX_INPUT
        and data[:4] == b"RIFF"
        and data[8:12] == b"WEBP"
        and int.from_bytes(data[4:8], "little") == len(data) - 8
        and data[12:16] in {b"VP8 ", b"VP8L", b"VP8X"}
    ):
        return False
    if data[12:16] == b"VP8X" and data[20] & _ANIMATION_FLAG:
        return False
    info = image_info(data)
    return info.known and 0 < max(info.width, info.height) <= _MAX_EDGE


async def transcode_static_sticker(data: bytes) -> bytes | None:
    """Use the existing ffmpeg dependency, stdin/stdout only, with bounded pixels."""
    if not _static_webp(data):
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-max_alloc",
            str(16 * 1024 * 1024),
            "-protocol_whitelist",
            "pipe",
            "-f",
            "webp_pipe",
            "-max_pixels",
            str(_MAX_EDGE**2),
            "-threads",
            "1",
            "-c:v",
            "webp",
            "-i",
            "pipe:0",
            "-map",
            "0:v:0",
            "-map_metadata",
            "-1",
            "-frames:v",
            "1",
            "-threads",
            "1",
            "-c:v",
            "png",
            "-f",
            "image2pipe",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        output, _ = await asyncio.wait_for(proc.communicate(data), timeout=5)
    except asyncio.TimeoutError:
        return None
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
    if proc.returncode != 0 or len(output) > _MAX_OUTPUT:
        return None
    output_info = image_info(output)
    if not output_info.static_photo or output_info.kind != "png":
        return None
    return output
