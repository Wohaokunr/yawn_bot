"""Exercise the project's Telegram adapter down to a synthetic HTTP boundary."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import AdapterConfig, BotConfig
from nonebot.adapters.telegram.exception import NetworkError
from nonebot.drivers import Response
from test_platform_identity import platform

if TYPE_CHECKING:
    from nonebot.drivers import Request

    from src.yawn_telegram_adapter import Adapter

__all__ = ["platform"]

_LIMIT = b'{"ok":false,"error_code":429,"parameters":{"retry_after":7}}'
_SUCCESS = b'{"ok":true,"result":true}'


class _Clock:
    now = 100.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.now += seconds


def _bot(adapter: Adapter, key: str) -> Bot:
    return Bot(
        adapter,
        key,
        config=BotConfig(
            token=f"{key}:synthetic", api_server="https://offline.invalid/"
        ),
    )


@pytest.fixture
def runtime(platform: Any) -> tuple[Adapter, _Clock]:  # noqa: ARG001 - initialize the plugin
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer
    from src.yawn_telegram_adapter import Adapter

    # No setup/registration, polling, real accounts, or HTTP connection.
    adapter = object.__new__(Adapter)
    adapter.adapter_config = AdapterConfig()
    clock = _Clock()
    adapter._outbound_pacers = {
        key: TelegramOutboundPacer(clock=clock.monotonic, sleep=clock.sleep)
        for key in ("12", "34")
    }
    return adapter, clock


@pytest.mark.asyncio
async def test_confirmed_429_retries_same_payload_before_queued_send(
    runtime: tuple[Adapter, _Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, clock = runtime
    bot = _bot(adapter, "12")
    order = []
    started, release = asyncio.Event(), asyncio.Event()

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        order.append((setup.json, clock.now))
        if len(order) == 1:
            started.set()
            await release.wait()
            return Response(429, content=_LIMIT)
        return Response(200, content=_SUCCESS)

    monkeypatch.setattr(TelegramAdapter, "request", request)
    first = {"chat_id": -45, "text": "first", "message_thread_id": 5}
    second = {"chat_id": "-45", "text": "second"}
    running = asyncio.create_task(adapter._call_api(bot, "send_message", **first))
    await asyncio.wait_for(started.wait(), timeout=5)
    queued = asyncio.create_task(adapter._call_api(bot, "send_message", **second))
    await asyncio.sleep(0)
    release.set()
    assert await asyncio.gather(running, queued) == [True, True]
    serialized = {key: str(value) for key, value in first.items()}
    assert order == [(serialized, 100), (serialized, 107), (second, 108)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "chat", "response_body"),
    [
        ("send_message", 42, None),
        (
            "send_message",
            42,
            b'{"ok":false,"error_code":429,"parameters":{"retry_after":"7"}}',
        ),
        ("send_message", "@channel", _LIMIT),
        ("delete_message", -42, _LIMIT),
    ],
    ids=["uncertain-timeout", "invalid-429", "channel-handle", "not-a-text-send"],
)
async def test_unconfirmed_or_out_of_scope_failure_is_not_retried(
    runtime: tuple[Adapter, _Clock],
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    chat: int | str,
    response_body: bytes | None,
) -> None:
    adapter, _ = runtime
    calls = []

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        calls.append(setup.url.path)
        if response_body is None:
            raise TimeoutError
        return Response(429, content=response_body)

    monkeypatch.setattr(TelegramAdapter, "request", request)
    payload = {"message_id": 1} if method == "delete_message" else {"text": "test"}
    with pytest.raises(NetworkError):
        await adapter._call_api(_bot(adapter, "12"), method, chat_id=chat, **payload)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_group_window_applies_to_negative_chat_only_and_is_scoped_to_bot(
    runtime: tuple[Adapter, _Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, clock = runtime
    times = []

    async def request(_adapter: TelegramAdapter, _setup: Request) -> Response:
        times.append(clock.now)
        return Response(200, content=_SUCCESS)

    monkeypatch.setattr(TelegramAdapter, "request", request)
    first, other = _bot(adapter, "12"), _bot(adapter, "34")
    for _ in range(20):
        await adapter._call_api(first, "send_message", chat_id=-42, text="group")
    await adapter._call_api(other, "send_message", chat_id=-42, text="other bot")
    await adapter._call_api(first, "send_message", chat_id=-42, text="group")
    for _ in range(21):
        await adapter._call_api(first, "send_message", chat_id=42, text="private")
    assert times == [*range(100, 120), 119, 160, *range(160, 181)]
