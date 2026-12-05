"""Exercise the album queue with real-shaped Telegram events and a fake clock."""

from typing import Any

import pytest
from test_telegram_album_ingress import _bot, _event, core

__all__ = ["core"]


@pytest.fixture
def queue_setup(core: Any) -> tuple[Any, Any, list[float]]:  # noqa: ARG001 - bootstrap
    from src.plugins.yawn_core.platform.telegram_album_ingress import (
        telegram_private_album_input,
    )
    from src.plugins.yawn_core.platform.telegram_album_queue import PrivateAlbumQueue

    def project(
        number: int, *, bot: str = "123", chat: int = 100, album: str = "album"
    ) -> Any:
        item = telegram_private_album_input(_bot(bot), _event(number, chat, album))
        assert item is not None
        return item

    now = [0.0]
    return PrivateAlbumQueue(clock=lambda: now[0]), project, now


def test_interleaved_albums_take_once_by_exact_bot_chat_and_group(
    queue_setup: tuple[Any, Any, list[float]],
) -> None:
    queue, item, now = queue_setup
    first = item(42)
    assert queue.add(first)
    now[0] = 1
    others = [item(45, bot="124"), item(44, chat=101), item(43, album="another")]
    assert all(queue.add(other) for other in others)
    assert queue.add(item(41))
    assert not queue.add(item(42))
    assert queue.take_ready(first.key) is None

    now[0] = 2
    assert [p.message_id for p in queue.take_ready(first.key)] == [41, 42]
    assert queue.take_ready(first.key) is None
    assert not queue.add(item(46))
    assert all(queue.take_ready(other.key) is None for other in others)
    now[0] = 3
    for other, number in zip(others, (45, 44, 43), strict=True):
        assert [p.message_id for p in queue.take_ready(other.key)] == [number]


def test_queue_full_preserves_existing_work_and_prunes_on_expiry(
    queue_setup: tuple[Any, Any, list[float]],
) -> None:
    queue, item, now = queue_setup
    for i in range(64):
        assert queue.add(item(1, album=f"album-{i}"))
    assert not queue.add(item(2, album="new"))
    now[0] = 1
    assert queue.add(item(2, album="album-0"))
    now[0] = 2
    old = item(1, album="album-0")
    assert [p.message_id for p in queue.take_ready(old.key)] == [1, 2]
    assert not queue.add(item(3, album="album-0"))
    assert not queue.add(item(1, album="new"))
    now[0] = 30
    assert queue.take_ready(item(1, album="album-1").key) is None
    assert queue.add(item(1, album="new"))


def test_mismatched_private_part_does_not_occupy_queue(
    queue_setup: tuple[Any, Any, list[float]],
) -> None:
    from dataclasses import replace

    queue, item, _ = queue_setup
    valid = item(1)
    for i in range(64):
        other = item(i + 2, chat=101, album=f"spoof-{i}")
        assert not queue.add(replace(other, message=valid.message))
    assert queue.add(valid)
