"""Bind the shared private web tools to one already-authorized Telegram ledger."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from .telegram_private_history import TelegramTextHistoryKey


@dataclass(frozen=True, slots=True)
class ScopedPrivateWeb:
    ledger: Path
    daily: int
    before_call: Callable[[], Awaitable[bool]]


def telegram_private_web_scope(
    key: TelegramTextHistoryKey,
    daily: int,
    before_call: Callable[[], Awaitable[bool]],
) -> ScopedPrivateWeb | None:
    if daily <= 0:
        return None

    from .web_search_policy import STATE_DIR

    path = (
        STATE_DIR
        / "telegram_private"
        / str(key.bot_id)
        / str(int(key.actor.user.platform_id))
        / f"{key.actor.storage_user_id}.json"
    )
    return ScopedPrivateWeb(path, daily, before_call)
