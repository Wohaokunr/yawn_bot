"""Offline pacing tests with a deterministic clock and synthetic attempts."""

from __future__ import annotations

import asyncio
import importlib
from dataclasses import dataclass
from typing import Any

import pytest
from test_platform_identity import platform

__all__ = ["platform"]


@dataclass
class _Clock:
    now: float = 100.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.now += seconds


@pytest.fixture
def pacer(platform: Any) -> Any:  # noqa: ARG001 - loads the platform plugin fixture
    module = importlib.import_module(
        "src.plugins.yawn_core.platform.telegram_rate_limit"
    )
    clock = _Clock()
    return (
        module.TelegramOutboundPacer(clock=clock.monotonic, sleep=clock.sleep),
        module.TelegramRateLimitError,
        clock,
    )


def _chat(platform: Any, key: str, *, group: bool = False) -> Any:
    kind = platform.IdentityKind.GROUP if group else platform.IdentityKind.USER
    return platform.ChatIdentity(platform.Platform.TELEGRAM, kind, key)


@pytest.mark.asyncio
async def test_same_chat_gap_and_group_rolling_window(
    platform: Any, pacer: Any
) -> None:
    limiter, _, clock = pacer
    stamps: list[float] = []

    async def send() -> None:
        stamps.append(clock.now)

    chat = _chat(platform, "-70", group=True)
    for _ in range(22):
        await limiter.send(chat, send)
    assert stamps == [100 + n for n in range(20)] + [160, 161]
    await limiter.send(_chat(platform, "8"), send)
    await limiter.send(_chat(platform, "9"), send)
    assert stamps[-2:] == [161, 161]
    with pytest.raises(ValueError, match="different platform"):
        await limiter.send(platform.qq_user(9), send)


@pytest.mark.asyncio
async def test_429_retry_stays_ahead_of_next_chat_message(
    platform: Any, pacer: Any
) -> None:
    limiter, limited, clock = pacer
    started = asyncio.Event()
    release = asyncio.Event()
    order: list[tuple[str, float]] = []

    async def first() -> str:
        order.append(("first", clock.now))
        if len(order) == 1:
            started.set()
            await release.wait()
            raise limited(7)
        return "one"

    async def second() -> str:
        order.append(("second", clock.now))
        return "two"

    chat = _chat(platform, "8")
    running = asyncio.create_task(limiter.send(chat, first))
    await started.wait()
    queued = asyncio.create_task(limiter.send(chat, second))
    await asyncio.sleep(0)
    release.set()
    assert await asyncio.gather(running, queued) == ["one", "two"]
    assert order == [("first", 100), ("first", 107), ("second", 108)]


@pytest.mark.asyncio
async def test_only_known_429_retries_and_long_cooldown_is_not_skipped(
    platform: Any, pacer: Any
) -> None:
    limiter, limited, clock = pacer
    attempts: list[float] = []

    async def rate_limited() -> None:
        attempts.append(clock.now)
        raise limited(5)

    async def timeout() -> None:
        attempts.append(clock.now)
        msg = "delivery outcome unknown"
        raise TimeoutError(msg)

    chat = _chat(platform, "8")
    with pytest.raises(limited):
        await limiter.send(chat, rate_limited)
    with pytest.raises(TimeoutError, match="outcome unknown"):
        await limiter.send(chat, timeout)
    assert attempts == [100, 105, 110]

    retry_delay = 120

    async def long_limit() -> None:
        attempts.append(clock.now)
        raise limited(retry_delay)

    with pytest.raises(limited):
        await limiter.send(chat, long_limit)
    with pytest.raises(limited) as blocked:
        await limiter.send(chat, timeout)
    assert blocked.value.retry_after == retry_delay
    assert attempts == [100, 105, 110, 111]
    clock.now += retry_delay
    with pytest.raises(TimeoutError):
        await limiter.send(chat, timeout)
    assert attempts == [100, 105, 110, 111, 231]


@pytest.mark.asyncio
async def test_blocked_lookups_do_not_extend_an_existing_cooldown(
    platform: Any, pacer: Any
) -> None:
    limiter, limited, clock = pacer
    chat = _chat(platform, "8")
    attempts: list[float] = []
    retry_delay = 120

    async def send() -> None:
        attempts.append(clock.now)
        if len(attempts) == 1:
            raise limited(retry_delay)

    with pytest.raises(limited):
        await limiter.send(chat, send)
    for stamp in (100.25, 100.75):
        clock.now = stamp
        with pytest.raises(limited) as blocked:
            await limiter.send(chat, send)
        assert blocked.value.retry_after == retry_delay
        assert attempts == [100]

    clock.now = 220.0
    await limiter.send(chat, send)
    assert attempts == [100, 220]


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_send_or_block_another_chat(
    platform: Any, pacer: Any
) -> None:
    limiter, _, clock = pacer
    held = asyncio.Event()
    names: list[str] = []

    async def first() -> None:
        names.append("first")
        await held.wait()

    async def other() -> None:
        names.append("other")

    chat = _chat(platform, "8")
    running = asyncio.create_task(limiter.send(chat, first))
    await asyncio.sleep(0)
    queued = asyncio.create_task(limiter.send(chat, other))
    await asyncio.sleep(0)
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    await limiter.send(_chat(platform, "9"), other)
    assert names == ["first", "other"]
    held.set()
    await running
    await limiter.send(chat, other)
    assert names == ["first", "other", "other"]
    assert clock.now == 101  # noqa: PLR2004 - deterministic synthetic clock


@pytest.mark.asyncio
async def test_guard_rechecks_after_queue_and_stops_wire_attempt(
    platform: Any, pacer: Any
) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
    )

    limiter, _, clock = pacer
    held = asyncio.Event()
    first_started = asyncio.Event()
    allowed = True
    checks: list[float] = []

    async def first() -> None:
        first_started.set()
        await held.wait()

    async def check() -> bool:
        checks.append(clock.now)
        return allowed

    async def guarded() -> None:
        pytest.fail("A revoked message must never reach the wire")

    chat = _chat(platform, "8")
    running = asyncio.create_task(limiter.send(chat, first))
    await asyncio.wait_for(first_started.wait(), 2)
    queued = asyncio.create_task(limiter.send(chat, guarded, before_attempt=check))
    await asyncio.sleep(0)
    assert checks == []
    allowed = False
    held.set()
    await running
    with pytest.raises(TelegramOutboundAuthorizationError):
        await queued
    assert checks == [101]


@pytest.mark.asyncio
async def test_guard_rechecks_before_confirmed_429_retry(
    platform: Any, pacer: Any
) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
    )

    limiter, limited, clock = pacer
    chat = _chat(platform, "8")
    checks: list[float] = []
    attempts: list[float] = []
    allowed = True

    async def check() -> bool:
        checks.append(clock.now)
        return allowed

    async def send() -> None:
        nonlocal allowed
        attempts.append(clock.now)
        allowed = False
        raise limited(7)

    with pytest.raises(TelegramOutboundAuthorizationError):
        await limiter.send(chat, send, before_attempt=check)
    assert checks == [100, 107]
    assert attempts == [100]


@pytest.mark.asyncio
async def test_pacing_starts_from_actual_attempt_after_slow_guard(
    platform: Any, pacer: Any
) -> None:
    limiter, _, clock = pacer
    chat = _chat(platform, "8")
    attempts: list[float] = []

    async def check() -> bool:
        await clock.sleep(3)
        return True

    async def send() -> None:
        attempts.append(clock.now)

    await limiter.send(chat, send, before_attempt=check)
    await limiter.send(chat, send)
    assert attempts == [103, 104]
