"""Check Telegram plain replies through the real adapter with synthetic HTTP."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram.exception import NetworkError
from nonebot.drivers import Response
from test_telegram_text_pacer_integration import _bot, platform, runtime

if TYPE_CHECKING:
    from nonebot.drivers import Request
    from test_telegram_text_pacer_integration import _Clock

    from src.yawn_telegram_adapter import Adapter

__all__ = ["platform", "runtime"]

_CHAT_ID = 42
_LIMIT = 4096


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parts",
    [
        ("中" * _LIMIT,),
        ("中" * (_LIMIT - 1), "🦊<b>纯文本</b>"),
        ("中" * (_LIMIT // 2) + "\n", "字" * _LIMIT, "末尾"),
    ],
    ids=["exact-limit", "astral-boundary", "prefer-newline"],
)
async def test_chunks_preserve_text_and_use_ordered_paced_plain_sends(
    runtime: tuple[Adapter, _Clock],
    monkeypatch: pytest.MonkeyPatch,
    parts: tuple[str, ...],
) -> None:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.platform.message import OutboundText
    from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound

    adapter, clock = runtime
    seen: list[tuple[str, float]] = []

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        payload = setup.json
        assert isinstance(payload, dict)
        assert payload["chat_id"] == str(_CHAT_ID)
        assert "parse_mode" not in payload
        seen.append((payload["text"], clock.now))
        message = {
            "message_id": len(seen),
            "date": 1,
            "chat": {"id": _CHAT_ID, "type": "private"},
        }
        return Response(200, content=json.dumps({"ok": True, "result": message}))

    monkeypatch.setattr(TelegramAdapter, "request", request)
    sender = TelegramTextOutbound(_bot(adapter, "12"))
    target = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(_CHAT_ID))
    start = clock.now
    assert await sender.send_plain_text_chunks(
        OutboundText(target, "".join(parts))
    ) == tuple(str(idx) for idx in range(1, len(parts) + 1))
    assert seen == [(text, start + i) for i, text in enumerate(parts)]
    assert all(len(text.encode("utf-16-le")) // 2 <= _LIMIT for text, _ in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "error", "expected_calls"),
    [
        ("x" * _LIMIT + "\ud800", UnicodeEncodeError, 0),
        ("x" * _LIMIT + " ", ValueError, 0),
        ("x" * (_LIMIT * 2) + "tail", NetworkError, 1),
    ],
    ids=["invalid-unicode-preflight", "blank-part-preflight", "no-replay-on-timeout"],
)
async def test_chunk_errors_do_not_retry_or_send_the_rest(
    runtime: tuple[Adapter, _Clock],
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    error: type[Exception],
    expected_calls: int,
) -> None:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.platform.message import OutboundText
    from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound

    adapter, _ = runtime
    calls: list[Request] = []

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        calls.append(setup)
        raise TimeoutError

    monkeypatch.setattr(TelegramAdapter, "request", request)
    sender = TelegramTextOutbound(_bot(adapter, "12"))
    target = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(_CHAT_ID))
    with pytest.raises(error):
        await sender.send_plain_text_chunks(OutboundText(target, text))
    assert len(calls) == expected_calls
