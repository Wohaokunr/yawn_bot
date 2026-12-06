"""Run one explicit, default-off Telegram reminder sweep for a single scope."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.exception import (
    ActionFailed,
    ApiNotAvailable,
    NetworkError,
)

from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)

from .telegram_private_due import select_telegram_private_due

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime
    from pathlib import Path

    from .telegram_private_due import TelegramDueReminder
    from .telegram_private_history import TelegramTextHistoryKey


_MAX_CLAIMS = 32
_AUTHORIZATION_TIMEOUT = 2.0


@dataclass(frozen=True, slots=True)
class TelegramReminderSweep:
    sent: int
    status: Literal["finished", "denied", "unavailable", "unconfirmed", "full"]


class TelegramPrivateReminderRehearsal:
    """No scheduler, identity discovery, agenda updates, or durable claims.

    A single instance suppresses a second attempt for any item that reached
    the send boundary, even after cancellation or an unconfirmed outcome.
    It is not a production scheduler: deduplication is not cross-process
    or restart-safe. The caller supplies a trusted, fresh policy check.
    """

    def __init__(
        self,
        bot: Bot,
        scope: TelegramTextHistoryKey,
        *,
        root: Path,
        authorize: Callable[[], Awaitable[TelegramTextHistoryKey | None]],
    ) -> None:
        if not isinstance(bot, Bot) or bot.self_id != str(scope.bot_id):
            msg = "Telegram reminder scope does not match the bot"
            raise ValueError(msg)
        self._scope = scope
        self._root = root
        self._authorize = authorize
        self._outbound = TelegramTextOutbound(bot)
        self._claims: dict[int, bool] = {}
        self._lock = asyncio.Lock()

    async def _allowed(self) -> bool:
        try:
            scope = await asyncio.wait_for(
                self._authorize(), timeout=_AUTHORIZATION_TIMEOUT
            )
        except asyncio.TimeoutError:
            return False
        return scope == self._scope

    async def sweep(
        self, *, after: datetime, through: datetime
    ) -> TelegramReminderSweep:
        """Check permission before the read and before each actual paced attempt."""
        async with self._lock:
            return await self._sweep(after=after, through=through)

    async def _sweep(
        self, *, after: datetime, through: datetime
    ) -> TelegramReminderSweep:
        if not await self._allowed():
            return TelegramReminderSweep(0, "denied")
        due = select_telegram_private_due(
            self._root, self._scope, after=after, through=through
        )
        if due is None:
            return TelegramReminderSweep(0, "unavailable")

        sent = 0
        for item in due:
            if item.item_id in self._claims:
                if not self._claims[item.item_id]:
                    return TelegramReminderSweep(sent, "unconfirmed")
                continue
            if len(self._claims) >= _MAX_CLAIMS:
                return TelegramReminderSweep(sent, "full")

            outcome = await self._send_one(item)
            if outcome != "finished":
                return TelegramReminderSweep(sent, outcome)
            sent += 1
        return TelegramReminderSweep(sent, "finished")

    async def _send_one(
        self, item: TelegramDueReminder
    ) -> Literal["finished", "denied", "unconfirmed"]:
        async def guard() -> bool:
            if not await self._allowed():
                return False
            self._claims[item.item_id] = False
            return True

        try:
            await self._outbound.send_guarded_private_text(
                OutboundText(self._scope.actor.user, f"提醒：{item.title}"),
                before_attempt=guard,
            )
        except TelegramOutboundAuthorizationError:
            return "denied"
        except (ActionFailed, ApiNotAvailable, NetworkError):
            return "unconfirmed"
        self._claims[item.item_id] = True
        return "finished"
