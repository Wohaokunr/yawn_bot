"""Unsupported private video/audio still gets a bounded, safe notice."""

from typing import Any

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_transport import _update

__all__ = ["platform", "wire"]

_LIMIT = 20 * 1024 * 1024


def _event(
    kind: str,
    *,
    size: int | None = None,
    album: bool = False,
    group: bool = False,
) -> Any:
    from src.yawn_telegram_media_update import parse_media_update

    update = _update(chat_type="group" if group else "private")
    msg = update["message"]
    del msg["text"]
    msg["caption"] = "/caption-not-to-be-echoed"
    if album:
        msg["media_group_id"] = "test-album"
    msg[kind] = {
        "file_id": "example_file_1",
        "file_unique_id": "test-file",
        "file_size": size,
        "file_name": "clip.mp4" if kind == "video" else "audio.mp3",
        "duration": 1,
    }
    if kind == "video":
        msg[kind].update(width=32, height=32)
    return parse_media_update(update)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("audio", "这种音频格式不支持转写，可改发 WAV、Ogg Opus 或语音消息。"),
        ("video", "暂不支持理解视频内容；可改发截图或文字。"),
    ],
)
async def test_unhandled_media_has_safe_notice_and_respects_transport_limit(
    wire: Any, kind: str, expected: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    for size in (None, _LIMIT):
        result = await prepare_telegram_private_media(wire.bot, _event(kind, size=size))
        assert result is not None and result.kind.value == kind
        assert result.notice == expected
        assert result.text is None and result.image is None
    over = _event(kind, size=_LIMIT + 1024 * 1024)
    result = await prepare_telegram_private_media(wire.bot, over)
    assert result is not None and result.notice is not None
    file_name = "clip.mp4" if kind == "video" else "audio.mp3"
    assert all(s in result.notice for s in (file_name, "21 MiB", "20 MiB"))
    assert "caption-not-to-be-echoed" not in result.notice
    assert not wire.metadata_requests and not wire.data_requests


@pytest.mark.asyncio
async def test_group_and_album_video_are_not_handled_by_private_notice(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    for event in (_event("video", album=True), _event("video", group=True)):
        assert event is not None
        assert await prepare_telegram_private_media(wire.bot, event) is None
    assert not wire.metadata_requests and not wire.data_requests
