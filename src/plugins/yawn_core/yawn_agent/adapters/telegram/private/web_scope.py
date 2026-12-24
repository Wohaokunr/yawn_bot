"""Bind the shared private web tools to one already-authorized Telegram ledger."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from .history import TelegramTextHistoryKey


@dataclass(frozen=True, slots=True)
class ScopedPrivateWeb:
    ledger: Path
    daily: int
    before_call: Callable[[], Awaitable[bool]]
    owner_id: int
    bot_id: int

    def effective_daily(self) -> int:
        """Reuse perks only for the authorized canonical key, never a platform ID."""
        from src.plugins.yawn_core.affinity_perks import bonus_limit

        return min(100, bonus_limit(self.daily, self.owner_id, "private_web_bonus"))


def telegram_private_web_scope(
    key: TelegramTextHistoryKey,
    daily: int,
    before_call: Callable[[], Awaitable[bool]],
) -> ScopedPrivateWeb | None:
    if daily <= 0:
        return None

    from src.plugins.yawn_core.yawn_agent.web_search.policy import STATE_DIR

    path = (
        STATE_DIR
        / "telegram_private"
        / str(key.bot_id)
        / str(int(key.actor.user.platform_id))
        / f"{key.actor.storage_user_id}.json"
    )
    return ScopedPrivateWeb(
        path, daily, before_call, key.actor.storage_user_id, key.bot_id,
    )
