"""Use real SDK media events, stubbed Telegram getFile, and stubbed file streams."""

from typing import Any

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_transport import _update

__all__ = ["platform", "wire"]


def _event(  # noqa: PLR0913 - independently vary synthetic event fields
    kind: str,
    *,
    size: int = 6,
    album: bool = False,
    group: bool = False,
    bot: bool = False,
    file_name: str = "notes.txt",
    mime: str | None = None,
) -> Any:
    from src.yawn_telegram_media_update import parse_media_update

    update = _update(text=None, chat_type="group" if group else "private")
    message = update["message"]
    message["from"]["is_bot"] = bot
    if album:
        message["media_group_id"] = "synthetic-album"
    del message["photo"]
    payload = {
        "file_id": "example_file_1",
        "file_unique_id": "unique",
        "file_size": size,
    }
    if kind == "photo":
        message["photo"] = [dict(payload, width=1, height=1)]
    elif kind == "voice":
        message["voice"] = dict(payload, duration=1)
    elif kind == "document":
        message["document"] = dict(payload, file_name=file_name)
    elif kind == "audio":
        message["audio"] = dict(
            payload, duration=1, mime_type=mime, file_name=file_name
        )
    else:
        message["text"] = "/unrelated"
    return parse_media_update(update)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["photo", "voice", "document"])
async def test_private_sdk_file_returns_bytes_and_preserves_kind(
    wire: Any, kind: str
) -> None:
    from src.plugins.yawn_core.platform.telegram_private_file import (
        download_telegram_private_file,
    )

    result = await download_telegram_private_file(wire.bot, _event(kind))
    assert result is not None and result.kind.value == kind and result.data == b"binary"
    assert len(wire.metadata_requests) == len(wire.data_requests) == 1
    assert wire.metadata_requests[0].json["file_id"] == "example_file_1"
    assert "binary" not in repr(result)


@pytest.mark.asyncio
async def test_private_file_keeps_size_limit_distinct_and_skips_network(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
    from src.plugins.yawn_core.platform.telegram_private_file import (
        download_telegram_private_file,
    )

    limit = 20 * 1024 * 1024
    with pytest.raises(MediaSizeLimitError) as caught:
        await download_telegram_private_file(
            wire.bot, _event("document", size=limit + 1)
        )
    error = caught.value
    assert (error.file_name, error.size_bytes, error.limit_bytes) == (
        "notes.txt",
        limit + 1,
        limit,
    )
    assert not wire.metadata_requests and not wire.data_requests


@pytest.mark.asyncio
async def test_bridge_ignores_album_group_bots_and_non_supported_content(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.platform.telegram_private_file import (
        download_telegram_private_file,
    )

    for event in (
        _event("photo", album=True),
        _event("photo", group=True),
        _event("voice", bot=True),
        _event("audio"),
        _event("text"),
    ):
        assert event is not None
        assert await download_telegram_private_file(wire.bot, event) is None
    assert not wire.metadata_requests and not wire.data_requests
