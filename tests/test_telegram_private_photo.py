"""Exercise Telegram SDK photo download and existing inline image input offline."""

import hashlib
import struct
import zlib
from base64 import b64decode
from typing import Any

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_file import _event

__all__ = ["platform", "wire"]


def _png(width: int = 1, height: int = 1, *, apng: bool = False) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + (chunk(b"acTL", struct.pack(">II", 2, 0)) if apng else b"")
        + chunk(b"IDAT", zlib.compress(b"\x00\x10\xa0\xf0"))
        + chunk(b"IEND", b"")
    )


@pytest.mark.asyncio
async def test_sdk_photo_becomes_existing_inline_input_without_paths_or_ids(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.platform.telegram_private_file import (
        download_telegram_private_file,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo import (
        telegram_private_photo_input,
    )
    from src.plugins.yawn_core.yawn_agent.media.provider import InlineMediaProvider

    image = _png()
    wire.body.parts = [image]
    file = await download_telegram_private_file(
        wire.bot, _event("photo", size=len(image))
    )
    assert file is not None
    media = telegram_private_photo_input(file)
    assert media is not None and media.mime_type == "image/png"
    assert media.local_path is media.source_url is media.remote_file_id is None
    assert media.asset_id is media.source_message_id is None
    assert media.content_hash == hashlib.sha256(image).hexdigest()
    block = InlineMediaProvider("offline", "offline").build_content_block(media)
    mime, content = block["image_url"]["url"].split(",", maxsplit=1)
    assert mime == "data:image/png;base64" and b64decode(content) == image


@pytest.mark.usefixtures("platform")
def test_photo_input_rejects_other_kinds_and_unsafe_headers() -> None:
    from src.plugins.yawn_core.platform.message import AttachmentKind
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
    from src.plugins.yawn_core.platform.telegram_private_file import TelegramPrivateFile
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo import (
        telegram_private_photo_input,
    )

    for kind in (
        AttachmentKind.STICKER,
        AttachmentKind.ANIMATION,
        AttachmentKind.DOCUMENT,
    ):
        assert telegram_private_photo_input(TelegramPrivateFile(kind, _png())) is None
    for invalid in (
        b"",
        b"not a picture",
        b"\x89PNG\r\n\x1a\n",
        b"GIF89a\x01\x00\x01\x00\x00\x00\x00",
        _png(0),
        _png(8193),
        _png(8192, 8192),
        _png(apng=True),
    ):
        photo = TelegramPrivateFile(AttachmentKind.PHOTO, invalid)
        assert telegram_private_photo_input(photo) is None
    limit = 20 * 1024 * 1024
    with pytest.raises(MediaSizeLimitError) as caught:
        telegram_private_photo_input(
            TelegramPrivateFile(AttachmentKind.PHOTO, b"x" * (limit + 1))
        )
    assert caught.value.limit_bytes == limit
