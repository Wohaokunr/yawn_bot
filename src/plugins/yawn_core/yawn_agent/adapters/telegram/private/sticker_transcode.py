# ruff: noqa: TID252
"""Convert bounded Telegram sticker formats for the existing image library."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from contextlib import suppress
from fractions import Fraction
from pathlib import Path

from src.plugins.yawn_core.yawn_agent.stickers.meta import image_info

from ..animation_transcode import _bounded_animation
from .tgs_renderer import EDGE as _TGS_EDGE
from .tgs_renderer import FPS as _TGS_FPS
from .tgs_renderer import MAX_FRAMES as _TGS_FRAMES
from .tgs_renderer import MAX_TGS_BYTES

_MIN_CONTAINER_BYTES = 30
_MAX_INPUT = 1024 * 1024
_MAX_EDGE = 512
_MAX_OUTPUT = 2 * 1024 * 1024
_ANIMATION_FLAG = 0x02
MAX_TELEGRAM_WEBM_STICKER_BYTES = 256 * 1024
_MAX_VIDEO_SECONDS = 3
_MAX_VIDEO_FPS = 30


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
    output = await _run_codec(
        "ffmpeg",
        (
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
        ),
        data,
    )
    if output is None:
        return None
    output_info = image_info(output)
    return output if output_info.static_photo and output_info.kind == "png" else None


async def transcode_video_sticker(data: bytes) -> bytes | None:
    """Convert native silent VP9 WebM stickers to GIF, not arbitrary videos."""
    if (
        not data.startswith(b"\x1a\x45\xdf\xa3")
        or b"\x42\x82\x84webm" not in data[:64]
        or len(data) > MAX_TELEGRAM_WEBM_STICKER_BYTES
    ):
        return None
    details = await _run_codec(
        "ffprobe",
        (
            "-v",
            "error",
            "-max_alloc",
            str(16 * 1024 * 1024),
            "-protocol_whitelist",
            "pipe",
            "-f",
            "matroska",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate:format=duration",
            "-of",
            "json",
            "pipe:0",
        ),
        data,
    )
    if details is None or not _is_video_sticker(details):
        return None
    gif = await _run_codec(
        "ffmpeg",
        (
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-max_alloc",
            str(16 * 1024 * 1024),
            "-protocol_whitelist",
            "pipe",
            "-f",
            "matroska",
            "-max_pixels",
            str(_MAX_EDGE**2),
            "-threads",
            "1",
            "-c:v",
            "libvpx-vp9",
            "-i",
            "pipe:0",
            "-filter_complex_threads",
            "1",
            "-filter_complex",
            "fps=15,split[a][b];[a]palettegen=reserve_transparent=1[p];[b][p]paletteuse",
            "-t",
            str(_MAX_VIDEO_SECONDS),
            "-frames:v",
            "45",
            "-map_metadata",
            "-1",
            "-an",
            "-sn",
            "-dn",
            "-f",
            "gif",
            "pipe:1",
        ),
        data,
    )
    return gif if gif is not None and _bounded_animation(gif) else None


def _is_video_sticker(details: bytes) -> bool:
    try:
        doc = json.loads(details)
        (video,) = doc["streams"]
        width, height = int(video["width"]), int(video["height"])
        duration = float(doc["format"]["duration"])
        fps = Fraction(video["r_frame_rate"])
        return (
            video["codec_type"] == "video"
            and video["codec_name"] == "vp9"
            and 0 < min(width, height) <= max(width, height) == _MAX_EDGE
            and 0 < duration <= _MAX_VIDEO_SECONDS
            and 0 < fps <= _MAX_VIDEO_FPS
        )
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        return False


_TGS_RUNNER = str(Path(__file__).with_name("tgs_renderer.py").resolve())


def _renderer_env() -> dict[str, str]:
    # Loader settings belong to the deployment, not to the attachment.
    return {k: os.environ[k] for k in ("LD_LIBRARY_PATH",) if k in os.environ}


async def tgs_renderer_available() -> bool:
    return (
        shutil.which("ffmpeg") is not None
        and await _run_codec(
            sys.executable, ("-I", _TGS_RUNNER, "--probe"), b"", env=_renderer_env()
        )
        == b""
    )


async def transcode_vector_sticker(data: bytes) -> bytes | None:
    if not 0 < len(data) <= MAX_TGS_BYTES or not data.startswith(b"\x1f\x8b"):
        return None
    frame_bytes = _TGS_EDGE**2 * 4
    frames = await _run_codec(
        sys.executable,
        ("-I", _TGS_RUNNER),
        data,
        env=_renderer_env(),
        max_output=frame_bytes * _TGS_FRAMES,
    )
    if not frames or len(frames) % frame_bytes:
        return None
    gif = await _run_codec(
        "ffmpeg",
        (
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "rawvideo",
            "-pixel_format",
            "bgra",
            "-video_size",
            f"{_TGS_EDGE}x{_TGS_EDGE}",
            "-framerate",
            str(_TGS_FPS),
            "-i",
            "pipe:0",
            "-filter_complex_threads",
            "1",
            "-filter_complex",
            "format=gbrap,unpremultiply=inplace=1:planes=7,format=bgra,"
            "split[a][b];[a]palettegen=reserve_transparent=1[p];[b][p]paletteuse",
            "-frames:v",
            str(_TGS_FRAMES),
            "-f",
            "gif",
            "pipe:1",
        ),
        frames,
    )
    return gif if gif is not None and _bounded_animation(gif) else None


async def _run_codec(
    binary: str,
    args: tuple[str, ...],
    data: bytes,
    *,
    max_output: int = _MAX_OUTPUT,
    env: dict[str, str] | None = None,
) -> bytes | None:
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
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
    return output if proc.returncode == 0 and len(output) <= max_output else None
