"""Read-only gates for the explicit Telegram private text pilot."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed

from .telegram_private_agent_identity import (
    resolve_telegram_private_agent_identity,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession

    from .telegram_private_agent_identity import TelegramPrivateAgentIdentity


_GUEST_POLICY_TIMEOUT_SECONDS = 2.0
_MAX_ENROLLED_USERS = 64
_MAX_NATIVE_ID_DIGITS = 16
_MAX_STORAGE_ID = 2**63 - 1


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivatePilotEnrollment:
    """Trusted local enrollment, keyed by bot, native user and canonical row."""

    bot_id: str
    user_id: str
    storage_user_id: int

    def __post_init__(self) -> None:
        valid_ids = all(
            type(value) is str
            and 0 < len(value) <= _MAX_NATIVE_ID_DIGITS
            and value.isascii()
            and value.isdecimal()
            and not value.startswith("0")
            for value in (self.bot_id, self.user_id)
        )
        if not (
            valid_ids
            and type(self.storage_user_id) is int
            and -_MAX_STORAGE_ID - 1 <= self.storage_user_id <= _MAX_STORAGE_ID
            and self.storage_user_id != 0
        ):
            msg = "Invalid Telegram private pilot enrollment"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivatePilotSettings:
    """An explicit snapshot, not a global config reader or a matcher."""

    pilot_enabled: bool = False
    private_agent_enabled: bool = False
    private_agent_auto_reply: bool = False
    allowed_bot_users: frozenset[tuple[str, str]] = frozenset()
    enrollment: frozenset[TelegramPrivatePilotEnrollment] | None = None
    media_enabled: bool = False
    documents_enabled: bool = False
    vision_enabled: bool = False
    outbound_enabled: bool = False
    auto_sticker_enabled: bool = False
    sandbox_inbox_enabled: bool = False
    sandbox_tools_enabled: bool = False
    sandbox_execution_enabled: bool = False
    sticker_intake_enabled: bool = False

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

    @classmethod
    def from_enrollment(
        cls,
        entries: frozenset[TelegramPrivatePilotEnrollment],
        *,
        pilot_enabled: bool = False,
    ) -> TelegramPrivatePilotSettings:
        """Build an explicit allowlist; deny invalid or ambiguous remaps."""
        if (
            not isinstance(entries, frozenset)
            or len(entries) > _MAX_ENROLLED_USERS
            or any(
                type(entry) is not TelegramPrivatePilotEnrollment for entry in entries
            )
        ):
            return cls()
        pairs = frozenset((entry.bot_id, entry.user_id) for entry in entries)
        if not pairs or len(pairs) != len(entries):
            return cls()
        snapshot = cls.from_private_agent(
            pilot_enabled=pilot_enabled, allowed_bot_users=pairs
        )
        return replace(snapshot, enrollment=entries)

    def permits_mapping(
        self, bot_id: str, user_id: str, actor: TelegramPrivateAgentIdentity
    ) -> bool:
        if self.enrollment is None:
            return True  # An existing explicit caller supplies its own guest decision.
        return any(
            entry.bot_id == bot_id
            and entry.user_id == user_id
            and entry.storage_user_id == actor.storage_user_id
            for entry in self.enrollment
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

    Exact local enrollment is itself the admission decision. Callers that
    only supply bot/user pairs still need a separate guest decision; WebUI
    credentials never grant admission here.
    """
    if not (
        settings.active
        and (settings.enrollment is not None or guest_allowed is not None)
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
        if not await telegram_private_allowed(session, int(bot.self_id), int(sid)):
            return None
        actor = await resolve_telegram_private_agent_identity(
            event, session, allow_media=settings.media_enabled
        )
        if actor is None or not settings.permits_mapping(bot.self_id, sid, actor):
            return None
        if guest_allowed is not None:
            allowed = await asyncio.wait_for(
                guest_allowed(actor), timeout=_GUEST_POLICY_TIMEOUT_SECONDS
            )
            if allowed is not True:
                actor = None
    except (asyncio.TimeoutError, SQLAlchemyError):
        # Unavailable policy is not permission. Returning a denial also lets
        # the pilot discard the temporary history for this exact scope.
        return None
    return actor
