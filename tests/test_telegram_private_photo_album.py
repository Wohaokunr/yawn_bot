"""Use typed album events, ordered photo preparation and synthetic Telegram HTTP."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_telegram_album_ingress import _bot
from test_telegram_file_download import platform, wire
from test_telegram_private_photo import _png
from test_telegram_private_transport import _update

__all__ = ["platform", "wire"]

_MIB = 1024 * 1024
_WINDOW = 2.0


def _part(
    bot: Any,
    number: int,
    size: int | None,
    *,
    group: str = "synthetic-album",
    kind: str = "photo",
) -> Any:
    from src.plugins.yawn_core.platform.telegram_album_ingress import (
        telegram_private_album_input,
    )
    from src.yawn_telegram_media_update import parse_media_update

    update = _update(text=None)
    message = update["message"]
    message.update(message_id=number, media_group_id=group, caption=f"照片 {number}")
    native = message.pop("photo")[0]
    native["file_id"] = f"file-{number}"
    if size is None:
        native.pop("file_size", None)
    else:
        native["file_size"] = size
    if kind == "photo":
        message["photo"] = [native]
    else:
        message[kind] = native
    event = parse_media_update(update)
    assert event is not None
    item = telegram_private_album_input(bot, event)
    assert item is not None
    return item


@pytest.mark.asyncio
async def test_photo_album_waits_and_preserves_order_only_for_bound_bot(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.platform.telegram_album_queue import PrivateAlbumQueue
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo_album import (
        take_telegram_private_photo_album,
    )

    png = _png()
    wire.body.parts = [png]
    clock = [0.0]
    queue = PrivateAlbumQueue(clock=lambda: clock[0])
    first = _part(wire.bot, 2, len(png))
    other = _part(wire.bot, 3, len(png), group="different-album")
    assert queue.add(first)
    assert queue.add(other)
    assert queue.add(_part(wire.bot, 1, len(png)))
    assert await take_telegram_private_photo_album(wire.bot, queue, first.key) is None
    clock[0] = _WINDOW
    assert (
        await take_telegram_private_photo_album(_bot("123"), queue, first.key) is None
    )
    assert not wire.metadata_requests

    result = await take_telegram_private_photo_album(wire.bot, queue, first.key)
    assert result is not None and result.notice is None
    assert [(p.caption, p.image.data) for p in result.photos] == [
        ("照片 1", png),
        ("照片 2", png),
    ]
    assert [r.json["file_id"] for r in wire.metadata_requests] == ["file-1", "file-2"]
    assert await take_telegram_private_photo_album(wire.bot, queue, first.key) is None
    assert queue.take_ready(other.key) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "kind", "notice"),
    [
        (None, "photo", "无法确认「photo-2.jpg」的大小"),
        (20 * _MIB, "photo", "合计 20,971,530 字节，超过整组读取的本地内存上限 20 MiB"),
        (20 * _MIB + 1, "photo", "无法下载「photo-2.jpg」"),
        (10, "document", "暂时只支持纯照片或纯文本文件相册。"),
    ],
)
async def test_whole_album_preflight_rejects_before_any_download(
    wire: Any, size: int | None, kind: str, notice: str
) -> None:
    from src.plugins.yawn_core.platform.telegram_album_queue import PrivateAlbumQueue
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo_album import (
        take_telegram_private_photo_album,
    )

    clock = [0.0]
    queue = PrivateAlbumQueue(clock=lambda: clock[0])
    first = _part(wire.bot, 1, 10)
    assert queue.add(first)
    assert queue.add(_part(wire.bot, 2, size, kind=kind))
    clock[0] = _WINDOW
    result = await take_telegram_private_photo_album(wire.bot, queue, first.key)
    assert result is not None and result.notice is not None and not result.photos
    assert notice in result.notice
    if size == 20 * _MIB + 1:
        assert "20971521 字节" in result.notice and "上限 20 MiB" in result.notice
    assert not wire.metadata_requests and not wire.data_requests


@pytest.mark.asyncio
async def test_second_download_failure_does_not_expose_partial_album(wire: Any) -> None:
    from src.plugins.yawn_core.platform.telegram_album_queue import PrivateAlbumQueue
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo_album import (
        take_telegram_private_photo_album,
    )

    png = _png()
    wire.body.parts = [png]
    clock = [0.0]
    queue = PrivateAlbumQueue(clock=lambda: clock[0])
    first = _part(wire.bot, 1, len(png))
    assert queue.add(first)
    assert queue.add(_part(wire.bot, 2, len(png) + 1))
    clock[0] = _WINDOW
    result = await take_telegram_private_photo_album(wire.bot, queue, first.key)
    assert result is not None and result.notice == "暂时无法下载这份 Telegram 相册。"
    assert not result.photos
    assert [r.json["file_id"] for r in wire.metadata_requests] == ["file-1", "file-2"]


@pytest.mark.asyncio
async def test_photo_album_stops_before_next_download_if_revoked(wire: Any) -> None:
    from src.plugins.yawn_core.platform.telegram_album import AlbumPart
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo_album import (
        prepare_telegram_private_photo_album,
    )

    png = _png()
    wire.body.parts = [png]
    inputs = [_part(wire.bot, i, len(png)) for i in (1, 2)]
    parts = tuple(
        AlbumPart(
            int(part.message.message_id), part.message.text, part.message.attachments[0]
        )
        for part in inputs
    )
    can_read = AsyncMock(side_effect=[True, False])
    result = await prepare_telegram_private_photo_album(
        wire.bot, parts, before_read=can_read
    )
    assert not result.photos and result.notice is None
    assert [r.json["file_id"] for r in wire.metadata_requests] == ["file-1"]
