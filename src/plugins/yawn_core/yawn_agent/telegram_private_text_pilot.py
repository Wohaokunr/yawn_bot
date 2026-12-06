"""Explicit Telegram text pilot; not registered as a normal message handler."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
)

from .telegram_private_history import TelegramPrivateTextHistory, TelegramTextHistoryKey
from .telegram_private_pilot_gate import authorize_telegram_private_pilot
from .telegram_private_profile import load_telegram_reply_length
from .telegram_private_text_turn import run_telegram_private_text_with_history

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from contextlib import AbstractAsyncContextManager
    from datetime import datetime
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .private_tools import PrivateTool
    from .telegram_private_agent_identity import TelegramPrivateAgentIdentity
    from .telegram_private_pilot_gate import TelegramPrivatePilotSettings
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
        profile_root: Path | None = None,
    ) -> None:
        self._authorize = authorize
        self._complete = complete
        self._tools = tuple(tools)
        self._profile_root = profile_root
        self._history = TelegramPrivateTextHistory()
        self._active: set[tuple[int, int]] = set()

    async def handle(
        self,
        bot: Bot,
        event: object,
        *,
        now: datetime,
        reserved_for_legacy: Callable[[], bool] | None = None,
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

        async def authorize() -> TelegramPrivateAgentIdentity | None:
            if reserved_for_legacy is not None and reserved_for_legacy():
                return None
            actor = await self._authorize(bot, event)
            if reserved_for_legacy is not None and reserved_for_legacy():
                return None
            return actor

        self._active.add(scope)
        try:
            return await self._reply(bot, incoming, now, authorize)
        finally:
            self._active.discard(scope)

    async def _reply(
        self,
        bot: Bot,
        incoming: IncomingMessage,
        now: datetime,
        authorize: Callable[[], Awaitable[TelegramPrivateAgentIdentity | None]],
    ) -> tuple[str, ...] | None:
        bot_id = int(bot.self_id)
        actor = await authorize()
        if actor is None or actor.user != incoming.sender:
            self._history.clear_scope(bot_id, incoming.sender)
            return None
        key = TelegramTextHistoryKey(bot_id, actor)
        self._history.retain_authorized_mapping(key)

        async def same_authorized_actor() -> bool:
            return await authorize() == actor

        reply_length = None
        if self._profile_root is not None and self._complete is not None:
            reply_length = await asyncio.to_thread(
                load_telegram_reply_length, self._profile_root, key
            )
            if not await same_authorized_actor():
                self._history.clear_scope(bot_id, incoming.sender)
                return None

        result = await run_telegram_private_text_with_history(
            key,
            self._history,
            incoming.text,
            self._tools,
            now=now,
            complete=self._complete,
            may_use_tools=same_authorized_actor,
            reply_length=reply_length,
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


def build_telegram_private_text_pilot(  # noqa: PLR0913 - explicit optional pilot dependencies
    *,
    settings: Callable[[], TelegramPrivatePilotSettings],
    session: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    guest_allowed: Callable[[TelegramPrivateAgentIdentity], Awaitable[bool]],
    complete: TelegramCompletion | None,
    tools: Iterable[PrivateTool],
    profile_root: Path | None = None,
) -> TelegramPrivateTextPilot:
    """Compose the explicit pilot with fresh settings and a short-lived read session.

    The caller chooses the guest policy and supplies the completion; this
    function doesn't register a matcher or enable the pilot. An optional
    trusted profile root supplies only a fixed reply-length preference. Session lifetime
    is one check, never a model call, tool round, or outbound send.
    """

    async def authorize(
        bot: Bot, event: PrivateMessageEvent
    ) -> TelegramPrivateAgentIdentity | None:
        snapshot = settings()
        if not snapshot.active:
            return None
        try:
            async with session() as db:
                return await authorize_telegram_private_pilot(
                    bot,
                    event,
                    db,
                    settings=snapshot,
                    guest_allowed=guest_allowed,
                )
        except SQLAlchemyError:
            return None

    return TelegramPrivateTextPilot(
        authorize=authorize, complete=complete, tools=tools, profile_root=profile_root
    )
