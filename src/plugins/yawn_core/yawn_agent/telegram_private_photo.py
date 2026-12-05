"""Prepare a downloaded Telegram private photo for the Agent's image inputs."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import check_media_download

from .media_provider import MediaInput
from .sticker_meta import image_info

if TYPE_CHECKING:
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile


_MAX_SIDE = 8192
_MAX_PIXELS = 32 * 1024 * 1024
_PHOTO_MIME = {"jpeg": "image/jpeg", "png": "image/png"}


def telegram_private_photo_input(file: TelegramPrivateFile) -> MediaInput | None:
    """Use an already-authorized download, with no I/O or provider call.

    Inspect the bytes, not user-supplied metadata. Only JPEG/PNG photo inputs
    with plausible dimensions are prepared here; this is header screening, not
    complete decode validation. Stickers and animations use a separate path.
    """
    if file.kind is not AttachmentKind.PHOTO:
        return None
    check_media_download(Platform.TELEGRAM, file_name=None, size_bytes=len(file.data))
    info = image_info(file.data)
    mime = _PHOTO_MIME.get(info.kind)
    if (
        mime is None
        or not info.known
        or info.animated
        or max(info.width, info.height) > _MAX_SIDE
        or info.width * info.height > _MAX_PIXELS
    ):
        return None
    return MediaInput(
        kind="image",
        content_hash=hashlib.sha256(file.data).hexdigest(),
        mime_type=mime,
        local_path=None,
        data=file.data,
    )
