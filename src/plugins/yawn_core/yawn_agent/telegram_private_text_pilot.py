"""Explicit Telegram text pilot; not registered as a normal message handler."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent

from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
)

from .telegram_private_history import TelegramPrivateTextHistory, TelegramTextHistoryKey
from .telegram_private_text_turn import run_telegram_private_text_with_history

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from datetime import datetime

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .private_tools import PrivateTool
    from .telegram_private_agent_identity import TelegramPrivateAgentIdentity
    from .telegram_private_text_turn import TelegramCompletion

_MAX_ACTIVE = 64
_MAX_BOT_ID_DIGITS = 16


class TelegramPrivateTextPilot:
    """Compose identity, tools, notices and delivery only when explicitly called.

    Authorization must be reevaluated using current platform mapping, private
    switch, guest policy and any pilot gates on each call. No default model,
    global instance, persistent writes, or matcher registration is provided.
    """

    def __init__(
        self,
        *,
        authorize: Callable[
            [Bot, PrivateMessageEvent], Awaitable[TelegramPrivateAgentIdentity | None]
        ],
        complete: TelegramCompletion | None,
        tools: Iterable[PrivateTool],
    ) -> None:
        self._authorize = authorize
        self._complete = complete
        self._tools = tuple(tools)
        self._history = TelegramPrivateTextHistory()
        self._active: set[tuple[int, int]] = set()

    async def handle(
        self, bot: Bot, event: object, *, now: datetime
    ) -> tuple[str, ...] | None:
        """Handle private plain text; leave all commands to their current routes."""
        if not isinstance(bot, Bot) or not isinstance(event, PrivateMessageEvent):
            return None
        incoming = incoming_from_telegram(event)
        if incoming is None or incoming.text.lstrip().startswith("/"):
            return None
        bot_id = bot.self_id
        if not (
            0 < len(bot_id) <= _MAX_BOT_ID_DIGITS
            and bot_id.isascii()
            and bot_id.isdecimal()
            and not bot_id.startswith("0")
        ):
            return None
        scope = (int(bot_id), event.chat.id)
        if scope in self._active or len(self._active) >= _MAX_ACTIVE:
            return None
        self._active.add(scope)
        try:
            return await self._reply(bot, event, incoming, now)
        finally:
            self._active.discard(scope)

    async def _reply(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        incoming: IncomingMessage,
        now: datetime,
    ) -> tuple[str, ...] | None:
        bot_id = int(bot.self_id)
        actor = await self._authorize(bot, event)
        if actor is None or actor.user != incoming.sender:
            self._history.clear_scope(bot_id, incoming.sender)
            return None
        key = TelegramTextHistoryKey(bot_id, actor)
        self._history.retain_authorized_mapping(key)

        async def same_authorized_actor() -> bool:
            return await self._authorize(bot, event) == actor

        result = await run_telegram_private_text_with_history(
            key,
            self._history,
            incoming.text,
            self._tools,
            now=now,
            complete=self._complete,
            may_use_tools=same_authorized_actor,
        )
        # Discard a result if a fresh check finds revocation or identity change.
        if result.authorization_lost or not await same_authorized_actor():
            self._history.clear_scope(bot_id, incoming.sender)
            return None
        outbound = TelegramTextOutbound(bot)
        if result.text:
            sent = await outbound.send_private_markdown(
                OutboundText(incoming.chat, result.text)
            )
            if sent:
                self._history.record_delivered(key, incoming.text, result.text)
            return sent
        if result.notice:
            return (
                await outbound.send_text(OutboundText(incoming.chat, result.notice)),
            )
        return None
