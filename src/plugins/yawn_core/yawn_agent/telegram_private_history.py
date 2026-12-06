"""Optional ephemeral history for an already authorized Telegram private scope."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.identity import IdentityKind, Platform

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.plugins.yawn_core.platform.identity import ChatIdentity

    from .telegram_private_agent_identity import TelegramPrivateAgentIdentity

_MAX_SESSIONS = 64
_MAX_TURNS = 4
_MAX_CHARS = 8_000
_TTL_SECONDS = 300.0


@dataclass(frozen=True, slots=True, repr=False)
class TelegramTextHistoryKey:
    """Never identify a conversation by an unqualified numeric chat ID."""

    bot_id: int
    actor: TelegramPrivateAgentIdentity

    def __post_init__(self) -> None:
        if (
            type(self.bot_id) is not int
            or self.bot_id <= 0
            or self.actor.user.platform is not Platform.TELEGRAM
            or self.actor.user.kind is not IdentityKind.USER
        ):
            msg = "需要 Telegram 私聊和明确的 Bot 身份"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True, repr=False)
class DeliveredTextPair:
    user: str
    assistant: str

    @property
    def chars(self) -> int:
        return len(self.user) + len(self.assistant)


@dataclass(frozen=True, slots=True, repr=False)
class _History:
    expires_at: float
    pairs: tuple[DeliveredTextPair, ...]


class TelegramPrivateTextHistory:
    """Fixed-size in-process history, with no global instance or persistent writes.

    Use only after authorizing the exact key. Only record pairs after verified
    delivery. Reading doesn't refresh retention; edits and revocation can clear
    the key. No tool call, model diagnostic, QQ row, or media is stored here.
    """

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._items: OrderedDict[TelegramTextHistoryKey, _History] = OrderedDict()

    def _prune(self, now: float) -> None:
        while self._items:
            entry = next(iter(self._items.values()))
            if entry.expires_at > now:
                break
            self._items.popitem(last=False)

    def prior(self, key: TelegramTextHistoryKey) -> tuple[DeliveredTextPair, ...]:
        self._prune(self._clock())
        entry = self._items.get(key)
        return entry.pairs if entry is not None else ()

    def record_delivered(
        self, key: TelegramTextHistoryKey, user_text: str, assistant_text: str
    ) -> bool:
        now = self._clock()
        self._prune(now)
        pair = DeliveredTextPair(user_text, assistant_text)
        if (
            pair.chars > _MAX_CHARS
            or not user_text.strip()
            or not assistant_text.strip()
        ):
            return False
        before = self._items.pop(key, None)
        pairs = (*before.pairs, pair) if before else (pair,)
        pairs = pairs[-_MAX_TURNS:]
        while sum(item.chars for item in pairs) > _MAX_CHARS:
            pairs = pairs[1:]
        self._items[key] = _History(now + _TTL_SECONDS, pairs)
        if len(self._items) > _MAX_SESSIONS:
            self._items.popitem(last=False)
        return True

    def clear(self, key: TelegramTextHistoryKey) -> None:
        self._items.pop(key, None)

    def retain_authorized_mapping(self, current: TelegramTextHistoryKey) -> None:
        """Drop history for superseded mappings of this exact bot/private user."""
        self._clear_scope(current.bot_id, current.actor.user, keep=current)

    def clear_scope(self, bot_id: int, user: ChatIdentity) -> None:
        """Forget only this bot/private user, including superseded storage IDs."""
        self._clear_scope(bot_id, user)

    def _clear_scope(
        self,
        bot_id: int,
        user: ChatIdentity,
        *,
        keep: TelegramTextHistoryKey | None = None,
    ) -> None:
        for key in tuple(self._items):
            if key != keep and key.bot_id == bot_id and key.actor.user == user:
                self.clear(key)
