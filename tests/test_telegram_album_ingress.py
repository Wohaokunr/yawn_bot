"""Project real Telegram SDK events into the existing opt-in album buffer."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.adapters.telegram.event import Event
from test_telegram_private_transport import PKG, _update
from test_telegram_private_transport import (
    core as core,  # noqa: PLC0414 - pytest fixture
)

if TYPE_CHECKING:
    from types import ModuleType


@pytest.fixture
def bridge(core: Any) -> ModuleType:  # noqa: ARG001 - imports plugin
    return importlib.import_module(PKG + "platform.telegram_album_ingress")


def _bot(id_text: str = "123") -> Bot:
    return Bot(Mock(), id_text, config=BotConfig(token="123:synthetic"))


def _event(number: int, user: int = 100, group: str = "album-id") -> Event:
    update = _update(text=None)
    message = update["message"]
    message.update(message_id=number, media_group_id=group)
    message["chat"]["id"] = message["from"]["id"] = user
    message["photo"][0]["file_id"] = f"synthetic-{number}"
    return Event.parse_event(update)


def test_album_from_two_native_events_stays_bound_to_exact_bot_and_private_chat(
    bridge: ModuleType,
) -> None:
    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.platform.telegram_album import PrivateAlbumBuffer

    bot = _bot()
    peer_a, peer_b = _event(42), _event(41)
    a = bridge.telegram_private_album_input(bot, peer_a)
    b = bridge.telegram_private_album_input(bot, peer_b)
    assert a.key == b.key == bridge.AlbumKey(123, 100, "album-id")
    assert incoming_from_telegram(peer_a) is None

    time = [0.0]
    buffer = PrivateAlbumBuffer(a.key, clock=lambda: time[0])
    assert buffer.add(a.key, a.message)
    for other in (
        bridge.telegram_private_album_input(_bot("124"), peer_b),
        bridge.telegram_private_album_input(bot, _event(41, user=101)),
        bridge.telegram_private_album_input(bot, _event(41, group="another-album")),
    ):
        assert other.key != a.key
        assert not buffer.add(other.key, other.message)
    assert buffer.add(b.key, b.message)
    assert buffer.take_ready() is None
    time[0] = 2.0
    assert [part.message_id for part in buffer.take_ready() or ()] == [41, 42]
    assert buffer.take_ready() is None


@pytest.mark.parametrize(
    "scenario", ["no album", "no attachment", "group", "bot sender", "invalid album id"]
)
def test_non_album_update_does_not_reach_the_buffer(
    bridge: ModuleType, scenario: str
) -> None:
    update = _update(text=None, chat_type="group" if scenario == "group" else "private")
    message = update["message"]
    if scenario != "no album":
        message["media_group_id"] = (
            "invalid whitespace" if scenario == "invalid album id" else "album-id"
        )
    if scenario == "no attachment":
        message.pop("photo")
        message["text"] = "not an album"
    if scenario == "bot sender":
        message["from"]["is_bot"] = True
    assert (
        bridge.telegram_private_album_input(_bot(), Event.parse_event(update)) is None
    )


@pytest.mark.parametrize(
    "bot_id", ["+123", "000123", "123:secret", "0", "９", str(1 << 52)]
)
def test_invalid_bot_identity_does_not_create_a_key(
    bridge: ModuleType, bot_id: str
) -> None:
    assert bridge.telegram_private_album_input(_bot(bot_id), _event(11)) is None
