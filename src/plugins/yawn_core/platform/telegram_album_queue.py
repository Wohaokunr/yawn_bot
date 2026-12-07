"""Bounded interleaved buffering for already-authorized private Telegram albums."""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from .telegram_album import PrivateAlbumBuffer

if TYPE_CHECKING:
    from collections.abc import Callable

    from .telegram_album import AlbumKey, AlbumPart
    from .telegram_album_ingress import TelegramAlbumInput


_MAX_KEYS = 64
_RETENTION_SECONDS = 30.0


@dataclass(frozen=True, slots=True)
class _Entry:
    expires_at: float
    buffer: PrivateAlbumBuffer


class PrivateAlbumQueue:
    """Single-owner, in-memory queue with a fixed capacity; does not schedule I/O.

    Each caller must check authorization before adding or taking. A taken
    album retains its key but clears its media; late duplicates cannot reopen
    it within 30 seconds. Expired keys are pruned on the next add or take.
    When full, reject new keys rather than evicting a different chat's work.
    """

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._entries: dict[AlbumKey, _Entry] = {}

    def _expire(self, now: float) -> None:
        for key in tuple(self._entries):
            if self._entries[key].expires_at <= now:
                del self._entries[key]

    def add(self, item: TelegramAlbumInput) -> bool:
        """Accept a part for its exact native key, never select another album."""
        now = self._clock()
        self._expire(now)
        entry = self._entries.get(item.key)
        if entry is not None:
            return entry.buffer.add(item.key, item.message)
        if len(self._entries) >= _MAX_KEYS:
            return False
        buffer = PrivateAlbumBuffer(item.key, clock=self._clock)
        if not buffer.add(item.key, item.message):
            return False
        self._entries[item.key] = _Entry(now + _RETENTION_SECONDS, buffer)
        return True

    def discard(self, key: AlbumKey) -> None:
        """Forget a cancelled collection so a new owner cannot inherit its parts."""
        self._entries.pop(key, None)

    def take_ready(self, key: AlbumKey) -> tuple[AlbumPart, ...] | None:
        """Take at most one ordered bundle for the authorized key."""
        self._expire(self._clock())
        entry = self._entries.get(key)
        return None if entry is None else entry.buffer.take_ready()
