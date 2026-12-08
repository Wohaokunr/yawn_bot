"""In-process per-bot Telegram pacing. No transport or request retries implied."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from math import ceil
from typing import TYPE_CHECKING, TypeVar

from src.plugins.yawn_core.metrics import record_telegram_outbound

from .identity import IdentityKind, Platform

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .identity import ChatIdentity

_CHAT_INTERVAL = 1.0
_GROUP_WINDOW = 60.0
_GROUP_ATTEMPTS = 20
_AUTO_WAIT_MAX = 60
_MAX_RETRY_AFTER = (1 << 31) - 1
_T = TypeVar("_T")


class TelegramRateLimitError(Exception):
    """Only raise for a confirmed 429 with a validated retry_after value."""

    def __init__(self, retry_after: int) -> None:
        if type(retry_after) is not int or not 1 <= retry_after <= _MAX_RETRY_AFTER:
            msg = "Telegram retry_after must be a positive integer in seconds"
            raise ValueError(msg)
        self.retry_after = retry_after
        super().__init__("Telegram has temporarily rate-limited this chat")


class TelegramOutboundAuthorizationError(Exception):
    """A private operation lost authorization before a queued wire attempt."""


@dataclass(slots=True)
class _Queue:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    attempts: deque[float] = field(default_factory=deque)
    next_attempt: float = 0.0
    retry_at: float = 0.0
    users: int = 0

    def trim(self, now: float) -> None:
        while self.attempts and self.attempts[0] <= now - _GROUP_WINDOW:
            self.attempts.popleft()

    def idle(self, now: float) -> bool:
        return (
            not self.users
            and self.next_attempt <= now
            and self.retry_at <= now
            and (not self.attempts or self.attempts[-1] <= now - _GROUP_WINDOW)
        )


class TelegramOutboundPacer:
    """Instantiate per Telegram bot on one event loop.

    Serializes attempts for one chat; any confirmed short 429 may be retried
    once before the next message in that chat. Network timeouts, application
    errors and cancellations always propagate without retry.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._queues: dict[ChatIdentity, _Queue] = {}
        self._next_prune = 0.0

    def _get_queue(self, chat: ChatIdentity) -> _Queue:
        now = self._clock()
        if now >= self._next_prune:
            self._queues = {
                key: value for key, value in self._queues.items() if not value.idle(now)
            }
            self._next_prune = now + _GROUP_WINDOW
        queue = self._queues.get(chat)
        if queue is None:
            queue = self._queues[chat] = _Queue()
        return queue

    async def _wait_turn(self, queue: _Queue, *, grouped: bool, units: int) -> None:
        while True:
            now = self._clock()
            queue.trim(now)
            due = max(queue.next_attempt, queue.retry_at)
            excess = len(queue.attempts) + units - _GROUP_ATTEMPTS
            if grouped and excess > 0:
                due = max(due, queue.attempts[excess - 1] + _GROUP_WINDOW)
            if queue.retry_at - now > _AUTO_WAIT_MAX:
                raise TelegramRateLimitError(ceil(queue.retry_at - now))
            if due <= now:
                return
            await self._sleep(due - now)

    async def send(
        self,
        chat: ChatIdentity,
        operation: Callable[[], Awaitable[_T]],
        *,
        units: int = 1,
        retry: bool = True,
        before_attempt: Callable[[], Awaitable[bool]] | None = None,
    ) -> _T:
        """Run after pacing; an optional guard is checked before every wire attempt.

        The guard must not call this pacer for the same chat. It runs after
        waiting and once more before any known-safe 429 retry.
        """
        if type(units) is not int or not 1 <= units <= _GROUP_ATTEMPTS:
            msg = "Invalid Telegram group rate-limit cost"
            raise ValueError(msg)
        if chat.platform is not Platform.TELEGRAM:
            msg = "Telegram pacing cannot be applied to a different platform"
            raise ValueError(msg)

        grouped = chat.kind is IdentityKind.GROUP
        queue = self._get_queue(chat)

        async def prepare_attempt() -> None:
            await self._wait_turn(queue, grouped=grouped, units=units)
            if before_attempt is not None and await before_attempt() is not True:
                msg = "Telegram outbound authorization changed"
                raise TelegramOutboundAuthorizationError(msg)
            now = self._clock()
            queue.next_attempt = now + _CHAT_INTERVAL
            if grouped:
                queue.trim(now)
                queue.attempts.extend([now] * units)

        queue.users += 1
        try:
            async with queue.lock:
                await prepare_attempt()
                try:
                    return await operation()
                except TelegramRateLimitError as exc:
                    record_telegram_outbound("rate_limited")
                    queue.retry_at = self._clock() + exc.retry_after
                    if not retry or exc.retry_after > _AUTO_WAIT_MAX:
                        raise
                await prepare_attempt()
                try:
                    return await operation()
                except TelegramRateLimitError as exc:
                    record_telegram_outbound("rate_limited")
                    queue.retry_at = self._clock() + exc.retry_after
                    raise
        finally:
            queue.users -= 1
