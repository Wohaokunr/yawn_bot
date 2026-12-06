"""Read-only gates for the explicit Telegram private text pilot."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from sqlalchemy.exc import SQLAlchemyError

from .telegram_private_agent_identity import (
    resolve_telegram_private_agent_identity,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession

    from .telegram_private_agent_identity import TelegramPrivateAgentIdentity


_GUEST_POLICY_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivatePilotSettings:
    """An explicit snapshot, not a global config reader or a matcher."""

    pilot_enabled: bool = False
    private_agent_enabled: bool = False
    private_agent_auto_reply: bool = False
    allowed_bot_users: frozenset[tuple[str, str]] = frozenset()

    @classmethod
    def from_private_agent(
        cls,
        *,
        pilot_enabled: bool = False,
        allowed_bot_users: frozenset[tuple[str, str]] = frozenset(),
    ) -> TelegramPrivatePilotSettings:
        """Read the shared switches without inheriting QQ or WebUI enrollment.

        Call afresh for each authorization. A Telegram pilot remains inactive
        unless its own explicit switch and exact bot/user enrollment are set.
        """
        from src.plugins.yawn_core.private_chat_bridge import private_agent_config

        return cls(
            pilot_enabled=pilot_enabled,
            private_agent_enabled=private_agent_config.private_agent_enabled,
            private_agent_auto_reply=private_agent_config.private_agent_auto_reply,
            allowed_bot_users=allowed_bot_users,
        )

    @property
    def active(self) -> bool:
        return (
            self.pilot_enabled is True
            and self.private_agent_enabled is True
            and self.private_agent_auto_reply is True
        )


async def authorize_telegram_private_pilot(
    bot: Bot,
    event: object,
    session: AsyncSession | async_scoped_session,
    *,
    settings: TelegramPrivatePilotSettings = TelegramPrivatePilotSettings(),
    guest_allowed: Callable[[TelegramPrivateAgentIdentity], Awaitable[bool]]
    | None = None,
) -> TelegramPrivateAgentIdentity | None:
    """Ask the pilot, existing feature switch, DB permission and guest policy.

    Caller supplies fresh values on each invocation, including the check
    immediately before dispatch. Unknown guest policy is denied, not
    interpreted as the WebUI guest credential/allowlist by default. No new
    native IDs are enrolled, and existing Telegram or QQ routes are untouched.
    """
    if not (
        settings.active
        and guest_allowed is not None
        and isinstance(bot, Bot)
        and isinstance(event, PrivateMessageEvent)
    ):
        return None
    sid = event.get_user_id()
    if (
        sid != str(event.chat.id)
        or (bot.self_id, sid) not in settings.allowed_bot_users
    ):
        return None
    try:
        actor = await resolve_telegram_private_agent_identity(event, session)
        if actor is None:
            return None
        allowed = await asyncio.wait_for(
            guest_allowed(actor), timeout=_GUEST_POLICY_TIMEOUT_SECONDS
        )
    except (asyncio.TimeoutError, SQLAlchemyError):
        # Unavailable policy is not permission. Returning a denial also lets
        # the pilot discard the temporary history for this exact scope.
        return None
    return actor if allowed is True else None
