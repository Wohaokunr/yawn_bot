"""Prepare downloaded private Telegram images for the existing vision input."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import check_media_download
from src.plugins.yawn_core.yawn_agent.media.provider import MediaInput
from src.plugins.yawn_core.yawn_agent.stickers.meta import image_info

if TYPE_CHECKING:
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile


_MAX_SIDE = 8192
_MAX_PIXELS = 32 * 1024 * 1024
_PHOTO_MIME = {"jpeg": "image/jpeg", "png": "image/png"}
_ANIMATION_MIME = {"gif": "image/gif"}


def telegram_private_photo_input(file: TelegramPrivateFile) -> MediaInput | None:
    """Use an already-authorized download, with no I/O or provider call.

    Inspect the bytes, not user-supplied metadata. Only JPEG/PNG photo inputs
    with plausible dimensions are prepared here; this is header screening, not
    complete decode validation. Stickers and animations use a separate path.
    """
    if file.kind is not AttachmentKind.PHOTO:
        return None
    return _image_input(file.data, _PHOTO_MIME, animated=False)


def telegram_private_animation_input(file: TelegramPrivateFile) -> MediaInput | None:
    """Use the same GIF image payload supported by QQ, not MP4 video."""
    if file.kind is not AttachmentKind.ANIMATION:
        return None
    return _image_input(file.data, _ANIMATION_MIME, animated=True)


def _image_input(
    data: bytes, formats: dict[str, str], *, animated: bool
) -> MediaInput | None:
    check_media_download(Platform.TELEGRAM, file_name=None, size_bytes=len(data))
    info = image_info(data)
    mime = formats.get(info.kind)
    if (
        mime is None
        or not info.known
        or info.animated != animated
        or (animated and not data.endswith(b";"))  # GIF trailer; skip truncated files.
        or max(info.width, info.height) > _MAX_SIDE
        or info.width * info.height > _MAX_PIXELS
    ):
        return None
    return MediaInput(
        kind="image",
        content_hash=hashlib.sha256(data).hexdigest(),
        mime_type=mime,
        local_path=None,
        data=data,
    )
