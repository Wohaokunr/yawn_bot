"""Prepare a bounded, simple static WebP in the explicit Telegram private route."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.yawn_agent.media.provider import MediaInput
from src.plugins.yawn_core.yawn_agent.stickers.meta import image_info

if TYPE_CHECKING:
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile

_MAX_BYTES = 1024 * 1024
_MAX_SIDE = 512
_MIN_CONTAINER_BYTES = 20


def telegram_private_sticker_input(file: TelegramPrivateFile) -> MediaInput | None:
    """Screen a simple VP8/VP8L container; no decoder, provider or storage here.

    Extended WebP, animation, and malformed containers use the text fallback.
    Structural screening is not complete pixel decoding.
    """
    data = file.data
    if (
        file.kind is not AttachmentKind.STICKER
        or not _MIN_CONTAINER_BYTES < len(data) <= _MAX_BYTES
        or data[:4] != b"RIFF"
        or data[8:12] != b"WEBP"
        or data[12:16] not in {b"VP8 ", b"VP8L"}
        or int.from_bytes(data[4:8], "little") != len(data) - 8
    ):
        return None
    size = int.from_bytes(data[16:20], "little")
    if size == 0 or _MIN_CONTAINER_BYTES + size + (size % 2) != len(data):
        return None
    info = image_info(data)
    if not info.known or max(info.width, info.height) > _MAX_SIDE:
        return None
    return MediaInput(
        kind="image",
        content_hash=hashlib.sha256(data).hexdigest(),
        mime_type="image/webp",
        local_path=None,
        data=data,
    )
