"""Static stickers use the offline SDK/HTTP harness with generated WebP bytes."""

import base64
import hashlib
from typing import Any

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_transport import _update

__all__ = ["platform", "wire"]

_WEBP = base64.b64decode("UklGRhwAAABXRUJQVlA4TA8AAAAvD8ADAAcQ9Y/+ByKi/wEA")
_DOWNLOAD_LIMIT = 20 * 1024 * 1024


def _event(*, group: bool = False, animated: bool = False, size: int = 36) -> Any:
    from src.yawn_telegram_media_update import parse_media_update

    update = _update(chat_type="group" if group else "private")
    message = update["message"]
    del message["text"]
    message["caption"] = "/private-caption"
    message["sticker"] = {
        "file_id": "example_file_1",
        "file_unique_id": "unique",
        "file_size": size,
        "width": 16,
        "height": 16,
        "type": "regular",
        "is_animated": animated,
        "is_video": False,
        "emoji": "🐈",
    }
    return parse_media_update(update)


@pytest.mark.asyncio
async def test_supported_static_sticker_is_prepared_as_webp(wire: Any) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    wire.body.parts = [_WEBP[:14], _WEBP[14:]]
    prepared = await prepare_telegram_private_media(wire.bot, _event(size=len(_WEBP)))
    assert prepared is not None and prepared.kind.value == "sticker"
    assert prepared.notice is None and prepared.text is None
    assert prepared.image is not None and prepared.image.mime_type == "image/webp"
    assert prepared.image.data == _WEBP
    assert prepared.image.content_hash == hashlib.sha256(_WEBP).hexdigest()
    assert prepared.image.local_path is None
    assert len(wire.metadata_requests) == len(wire.data_requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        _WEBP[:-1],
        _WEBP + b"unexpected",
        _WEBP[:12] + b"VP8X" + _WEBP[16:],
        b"not a webp",
    ],
)
async def test_unknown_static_sticker_bytes_use_emoji(wire: Any, body: bytes) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    wire.body.parts = [body]
    prepared = await prepare_telegram_private_media(wire.bot, _event(size=len(body)))
    assert prepared is not None and prepared.notice == "[未能识别贴纸 🐈]"
    assert prepared.text is None and prepared.image is None


@pytest.mark.asyncio
async def test_oversize_group_and_animated_skip_download(wire: Any) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    result = await prepare_telegram_private_media(
        wire.bot, _event(size=_DOWNLOAD_LIMIT + 1024 * 1024)
    )
    assert result is not None and result.notice is not None
    assert "21 MiB" in result.notice and "20 MiB" in result.notice
    fallback = await prepare_telegram_private_media(wire.bot, _event(animated=True))
    assert fallback is not None and fallback.notice == "[未能识别贴纸 🐈]"
    assert await prepare_telegram_private_media(wire.bot, _event(group=True)) is None
    assert not wire.metadata_requests and not wire.data_requests
