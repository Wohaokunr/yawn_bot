"""Synthetic private-album metadata only; no incoming listeners, network or media."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from test_platform_identity import platform

__all__ = ["platform"]


@pytest.fixture
def album(platform: Any) -> Any:
    return importlib.import_module(f"{platform.__name__}.telegram_album")


def _part(
    p: Any, number: str, chat_id: str = "12", kind: str = "photo", caption: str = ""
) -> Any:
    user = p.ChatIdentity(p.Platform.TELEGRAM, p.IdentityKind.USER, chat_id)
    attachment = p.Attachment(p.AttachmentKind(kind), f"synthetic-{number}")
    return p.IncomingMessage(user, user, number, caption, (attachment,))


def test_order_duplicate_first_wins_and_fixed_window(platform: Any, album: Any) -> None:
    tick = [1.0]
    key = album.AlbumKey(1, 12, "same")
    buf = album.PrivateAlbumBuffer(key, clock=lambda: tick[0])
    assert buf.add(key, _part(platform, "10", caption="ten"))
    tick[0] = 2.999
    assert buf.add(key, _part(platform, "2", kind="video", caption="two"))
    assert not buf.add(key, _part(platform, "10", caption="replacement"))
    assert buf.take_ready() is None
    tick[0] = 3.0
    assert not buf.add(key, _part(platform, "1"))
    assert [
        (p.message_id, p.caption, p.attachment.file_id) for p in buf.take_ready()
    ] == [
        (2, "two", "synthetic-2"),
        (10, "ten", "synthetic-10"),
    ]
    assert buf.take_ready() is None
    assert not buf.add(key, _part(platform, "1"))


def test_never_blends_or_accepts_foreign_sources(platform: Any, album: Any) -> None:
    key = album.AlbumKey(1, 12, "same")
    buf = album.PrivateAlbumBuffer(key, clock=lambda: 0.0)
    msg = _part(platform, "2")
    for foreign in [
        album.AlbumKey(2, 12, "same"),
        album.AlbumKey(1, 11, "same"),
        album.AlbumKey(1, 12, "different"),
    ]:
        assert not buf.add(foreign, msg)
    assert not buf.add(key, _part(platform, "2", chat_id="11"))
    assert not buf.add(
        key, platform.incoming_from_qq(user_id=12, message_id=2, text="")
    )
    group = platform.ChatIdentity(
        platform.Platform.TELEGRAM, platform.IdentityKind.GROUP, "12"
    )
    assert not buf.add(
        key, platform.IncomingMessage(msg.sender, group, "2", "", msg.attachments)
    )
    assert buf.add(key, msg)


def test_cap_and_invalid_parts_do_not_replace_valid_parts(
    platform: Any, album: Any
) -> None:
    tick = [0.0]
    key = album.AlbumKey(1, 12, "g")
    buf = album.PrivateAlbumBuffer(key, clock=lambda: tick[0])
    for invalid in ["0", "00", "\uff10\uff12", "-1", "9" * 100]:
        assert not buf.add(key, _part(platform, invalid))
    assert not buf.add(key, _part(platform, "1", kind="voice"))
    assert not buf.add(key, _part(platform, "1", caption="x" * 1025))
    msg = _part(platform, "1")
    for items in [(), msg.attachments * 2]:
        assert not buf.add(
            key, platform.IncomingMessage(msg.sender, msg.chat, "1", "", items)
        )
    for n in range(1, 11):
        assert buf.add(key, _part(platform, str(n), kind="document"))
    assert not buf.add(key, _part(platform, "11"))
    tick[0] = 2.0
    assert [p.message_id for p in buf.take_ready()] == list(range(1, 11))


@pytest.mark.parametrize(
    "bot,chat,group",
    [(True, 12, "g"), (1, -12, "g"), (1, 12, ""), (1, 12, "a b"), (1, 12, "a" * 129)],
)
def test_key_rejects_invalid_source(
    album: Any, bot: Any, chat: int, group: str
) -> None:
    with pytest.raises(ValueError):
        album.AlbumKey(bot, chat, group)
