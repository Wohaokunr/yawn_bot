"""Isolated renderer for Telegram's vector-only TGS format, using Debian rlottie."""

from __future__ import annotations

import ctypes as c
import gzip
import io
import json
import sys

MAX_TGS_BYTES = 64 * 1024
EDGE = 256
FPS = 15
MAX_FRAMES = 3 * FPS
SONAME = "librlottie.so.0-1"
_MAX_JSON = 512 * 1024


def _vector_document(data: bytes) -> tuple[bytes, int, int] | None:
    if not data.startswith(b"\x1f\x8b") or len(data) > MAX_TGS_BYTES:
        return None
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        raw = stream.read(_MAX_JSON + 1)
    if len(raw) > _MAX_JSON or not isinstance(doc := json.loads(raw), dict):
        return None
    rate, start, end = (doc.get(k) for k in ("fr", "ip", "op"))
    if (
        (doc.get("w"), doc.get("h")) != (512, 512)
        or type(rate) is not int
        or rate not in (30, 60)
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= start + 3 * rate
        or not isinstance(doc.get("layers"), list)
    ):
        return None
    # Precompositions are allowed. Images, text and external media are not.
    queue = [doc]
    while queue:
        item = queue.pop()
        if isinstance(item, list):
            queue.extend(item)
        elif isinstance(item, dict):
            if item.get("ty") in (1, 2, 5, 6, 9) or any(
                isinstance(item.get(key), str) for key in ("p", "u", "x")
            ):
                return None
            queue.extend(item.values())
    return raw, end - start, rate // FPS


def _render(library: c.CDLL, raw: bytes, count: int, stride: int) -> None:
    library.lottie_animation_from_data.argtypes = [c.c_char_p] * 3
    library.lottie_animation_from_data.restype = c.c_void_p
    library.lottie_animation_get_totalframe.argtypes = [c.c_void_p]
    library.lottie_animation_get_totalframe.restype = c.c_size_t
    library.lottie_animation_render.argtypes = [
        c.c_void_p,
        c.c_size_t,
        c.POINTER(c.c_uint32),
        *([c.c_size_t] * 3),
    ]
    library.lottie_animation_render.restype = None
    library.lottie_animation_destroy.argtypes = [c.c_void_p]
    library.lottie_animation_destroy.restype = None
    animation = library.lottie_animation_from_data(raw, b"", b"")
    if not animation:
        raise ValueError
    try:
        if library.lottie_animation_get_totalframe(animation) != count:
            raise ValueError
        pixels = (c.c_uint32 * (EDGE * EDGE))()
        for frame in range(0, count, stride):
            c.memset(pixels, 0, c.sizeof(pixels))
            library.lottie_animation_render(
                animation, frame, pixels, EDGE, EDGE, EDGE * 4
            )
            sys.stdout.buffer.write(bytes(pixels))
    finally:
        library.lottie_animation_destroy(animation)


def _main() -> int:
    try:
        import resource

        if sys.byteorder != "little":
            return 1
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
        library = c.CDLL(SONAME)
        if sys.argv[1:] == ["--probe"]:
            return 0
        src = _vector_document(sys.stdin.buffer.read(MAX_TGS_BYTES + 1))
        if src is None:
            return 1
        _render(library, *src)
    except (OSError, ValueError, EOFError, RecursionError):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
