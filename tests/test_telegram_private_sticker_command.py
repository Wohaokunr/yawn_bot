"""Explicit sticker commands send only a preapproved private catalog asset."""

from __future__ import annotations

import base64
import json
from copy import deepcopy
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram.event import Event, PrivateMessageEvent
from nonebot.drivers import Response
from test_telegram_animation_transcode import _GIF
from test_telegram_media_upload import _message, _success, clock, wire
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

    from nonebot.drivers import Request

__all__ = ["chat", "clock", "pilot", "platform", "runtime", "wire"]

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOQXHUXAAKAAa"
    "EaTtXJAAAAAElFTkSuQmCC"
)
_QUERY = "挥手"


@pytest.fixture
def assets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    return tmp_path


def _index(
    root: Path,
    data: bytes = _PNG,
    *,
    catalog_packs: list[dict[str, object]] | None = None,
    fields: dict[str, object] | None = None,
    filename: str = "wave.png",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    item = {
        "id": "wave",
        "file": filename,
        "name": _QUERY,
        "aliases": ["你好"],
        "status": "active",
        "enabled": True,
        **(fields or {}),
    }
    (root / filename).write_bytes(data)
    path = root / "index.json"
    path.write_text(
        json.dumps({"stickers": [item], "packs": catalog_packs or []}), encoding="utf-8"
    )
    return path


def _scope(bot_id: str, user: int = TELEGRAM_ID, canonical: int = _STORAGE_ID) -> Any:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )

    actor = agent_identity.TelegramPrivateAgentIdentity(
        ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(user)), canonical
    )
    return TelegramTextHistoryKey(int(bot_id), actor)


def _directory(assets: Path, key: Any) -> Path:
    return (
        assets
        / "telegram"
        / "private_stickers"
        / str(key.bot_id)
        / key.actor.user.platform_id
        / str(key.actor.storage_user_id)
    )


def _command() -> PrivateMessageEvent:
    event = Event.parse_event(_update(text=f"/表情 {_QUERY}"))
    assert isinstance(event, PrivateMessageEvent)
    return event


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "asset",
    [(_PNG, "wave.png", "sendPhoto"), (_GIF, "wave.gif", "sendAnimation")],
)
async def test_scoped_alias_sends_exactly_one_asset_through_registered_pilot(
    pilot: Any,
    chat: Any,
    assets: Path,
    monkeypatch: pytest.MonkeyPatch,
    asset: tuple[bytes, str, str],
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    data, filename, api = asset
    _, enable, _, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    enroll = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enroll: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
    }
    _index(_directory(assets, _scope(bot.self_id)), data, filename=filename)
    _index(assets / "reactions", b"not the Telegram photo")
    requests: list[Request] = []

    async def request(_adapter: object, setup: Request) -> Response:
        requests.append(setup)
        return _success(_message(91, TELEGRAM_ID))

    monkeypatch.setattr(type(bot.adapter), "request", request)
    complete = AsyncMock()
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None

    async def dispatch() -> None:
        await bot.adapter._Adapter__handle_update(
            bot, deepcopy(_update(text="/表情 你好"))
        )

    try:
        await dispatch()
        assert not requests
        config["YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND"] = "1"
        await dispatch()
        (sent,) = requests
        assert sent.url.path.endswith(f"/{api}")
        assert sent.data is not None and sent.data["chat_id"] == str(TELEGRAM_ID)
        assert sent.files is not None and sent.files[0][1][1] == data
        config[enroll] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID + 1}"
        await dispatch()
        assert requests == [sent]
        complete.assert_not_awaited()
    finally:
        matcher.destroy()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "wrong", ["qq", "other_bot", "other_chat", "remapped", "index_symlink"]
)
async def test_an_equal_name_in_another_library_cannot_send(
    wire: Any, assets: Path, wrong: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import sticker_send

    outbound, calls, replies = wire
    bot = outbound._bot
    scope = _scope(bot.self_id)
    alternate = {
        "other_bot": _scope(str(scope.bot_id + 1)),
        "other_chat": _scope(bot.self_id, user=TELEGRAM_ID + 1),
        "remapped": _scope(bot.self_id, canonical=_STORAGE_ID + 1),
    }
    if wrong in alternate:
        _index(_directory(assets, alternate[wrong]))
    else:
        foreign = _index(assets / "reactions")
        if wrong == "index_symlink":
            directory = _directory(assets, scope)
            directory.mkdir(parents=True)
            (directory / "wave.png").write_bytes(_PNG)
            (directory / "index.json").symlink_to(foreign)
    replies.append(_success(_message(91, TELEGRAM_ID)))
    await sticker_send.send_telegram_private_sticker(
        bot, _command(), scope, _QUERY, before_attempt=AsyncMock(return_value=True)
    )
    (notice,) = calls
    assert notice.url.path.endswith("/sendMessage")
    assert "没有可用" in notice.json["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"status": "pending"},
        {"status": "not-recognized"},
        {"enabled": False},
        {"deleted_at": "2026-09-01"},
        {"groups": [11123]},
        {"packs": ["grouponly"]},
        {"file": "../wave.png"},
    ],
)
async def test_sticker_must_be_approved_for_this_private_account(
    wire: Any, assets: Path, fields: dict[str, object]
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import sticker_send

    outbound, calls, replies = wire
    bot = outbound._bot
    scope = _scope(bot.self_id)
    directory = _directory(assets, scope)
    directory.parent.mkdir(parents=True)
    (directory.parent / "wave.png").write_bytes(_PNG)
    _index(
        directory,
        catalog_packs=[{"id": "grouponly", "name": "群专用", "groups": [11123]}],
        fields=fields,
    )
    replies.append(_success(_message(91, TELEGRAM_ID)))
    await sticker_send.send_telegram_private_sticker(
        bot, _command(), scope, _QUERY, before_attempt=AsyncMock(return_value=True)
    )
    (notice,) = calls
    assert notice.url.path.endswith("/sendMessage")
    assert "没有可用" in notice.json["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", ["mapping", "asset"])
async def test_revocation_during_rate_limit_prevents_second_attempt(
    wire: Any, assets: Path, monkeypatch: pytest.MonkeyPatch, revoked: str
) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import sticker_send

    outbound, _, _ = wire
    bot = outbound._bot
    scope = _scope(bot.self_id)
    path = _index(_directory(assets, scope))
    allowed = True
    calls = []

    async def request(_adapter: object, setup: Request) -> Response:
        nonlocal allowed
        calls.append(setup.url.path)
        if revoked == "mapping":
            allowed = False
        else:
            path.unlink()
        return Response(
            429, content=b'{"ok":false,"error_code":429,"parameters":{"retry_after":1}}'
        )

    async def authorize() -> bool:
        return allowed

    monkeypatch.setattr(TelegramAdapter, "request", request)
    with pytest.raises(TelegramOutboundAuthorizationError):
        await sticker_send.send_telegram_private_sticker(
            bot, _command(), scope, _QUERY, before_attempt=authorize
        )
    (path_sent,) = calls
    assert path_sent.endswith("/sendPhoto")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["caption", "forwarded", "denied"])
async def test_noncommand_sources_cannot_fetch_the_scoped_catalog(
    wire: Any, assets: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_send as output,
    )

    outbound, calls, _ = wire
    bot = outbound._bot
    scope = _scope(bot.self_id)
    _index(_directory(assets, scope))
    raw = _update(text=None if case == "caption" else f"/表情 {_QUERY}")
    if case == "caption":
        raw["message"]["caption"] = f"/表情 {_QUERY}"
    if case == "forwarded":
        raw["message"]["forward_origin"] = {
            "type": "hidden_user",
            "sender_user_name": "Other",
            "date": 1,
        }
    event = Event.parse_event(raw)
    assert isinstance(event, PrivateMessageEvent)
    disk = AsyncMock()
    monkeypatch.setattr(output.asyncio, "to_thread", disk)
    result = await output.send_telegram_private_sticker(
        bot,
        event,
        scope,
        _QUERY,
        before_attempt=AsyncMock(return_value=case != "denied"),
    )
    assert result is None and not calls
    disk.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [b"GIF89a invalid", _GIF[:-1], _PNG + bytes(65536)],
    ids=["invalid", "truncated", "oversize"],
)
async def test_unsupported_or_oversize_assets_only_get_a_notice(
    wire: Any, assets: Path, monkeypatch: pytest.MonkeyPatch, data: bytes
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_send as output,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings

    outbound, calls, replies = wire
    bot = outbound._bot
    scope = _scope(bot.self_id)
    _index(_directory(assets, scope), data)
    monkeypatch.setattr(
        output, "load_settings", lambda: StickerSettings(max_bytes=64 * 1024)
    )
    replies.append(_success(_message(91, TELEGRAM_ID)))
    await output.send_telegram_private_sticker(
        bot, _command(), scope, _QUERY, before_attempt=AsyncMock(return_value=True)
    )
    (notice,) = calls
    assert notice.url.path.endswith("/sendMessage")
    assert "未发送" in notice.json["text"]
