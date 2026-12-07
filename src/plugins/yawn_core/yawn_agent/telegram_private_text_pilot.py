"""Explicit Telegram text pilot; not registered as a normal message handler."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)

from .telegram_private_agenda import (
    TASK_COMMAND,
    format_telegram_private_agenda,
    update_telegram_tasks,
)
from .telegram_private_history import TelegramPrivateTextHistory, TelegramTextHistoryKey
from .telegram_private_pilot_gate import authorize_telegram_private_pilot
from .telegram_private_profile import (
    load_telegram_private_note,
    load_telegram_reply_length,
    private_note_content,
    valid_telegram_private_note,
    write_telegram_private_note,
)
from .telegram_private_text_turn import (
    is_bounded_telegram_text,
    run_telegram_private_text_with_history,
)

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
    from .telegram_private_text_turn import TelegramCompletion, TelegramTextTurnResult

_MAX_ACTIVE = 64
_MAX_BOT_ID_DIGITS = 16
_AGENDA_COMMAND = "/我的日程"
_READ_NOTE = "/我的记忆"
_SAVE_NOTE = "/记住"
_CLEAR_NOTE = "/忘记"
_RETRY_COMMAND = "/重试"
_RETRY_HELP = "请回复你在本私聊里发送的原始纯文字消息，并发送 /重试。"


def _quoted_retry_text(
    event: PrivateMessageEvent, incoming: IncomingMessage
) -> str | None:
    quoted = event.reply_to_message
    if not isinstance(quoted, PrivateMessageEvent) or not (
        0 < quoted.message_id < event.message_id
    ):
        return None
    source = incoming_from_telegram(quoted)
    if (
        source is None
        or source.sender != incoming.sender
        or source.chat != incoming.chat
        or source.text.lstrip().startswith("/")
        or not is_bounded_telegram_text(source.text)
    ):
        return None
    return source.text


def _memory_command(text: str) -> tuple[str, str] | None:
    words = text.split(maxsplit=1)
    if words in ([_READ_NOTE], [_CLEAR_NOTE]):
        return words[0], ""
    if words and words[0] == _SAVE_NOTE:
        return _SAVE_NOTE, "".join(words[1:])
    return None


def _memory_notice(
    root: Path, scope: TelegramTextHistoryKey, command: str, text: str
) -> str:
    if command == _READ_NOTE:
        note = load_telegram_private_note(root, scope)
        return f"你的私聊记忆：{note}" if note is not None else "没有可读取的私聊记忆。"
    if command == _CLEAR_NOTE:
        if write_telegram_private_note(root, scope, None):
            return "私聊记忆已清除。"
        return "暂时无法清除私聊记忆，请稍后重试。"
    return _save_note_notice(root, scope, text)


def _save_note_notice(root: Path, scope: TelegramTextHistoryKey, text: str) -> str:
    if not valid_telegram_private_note(text):
        return "用法：/记住 一行文字（最多 240 字）。"
    if (safe_note := private_note_content(text)) is None:
        return "这条内容不适合保存为记忆；原有记忆未更改。"
    if write_telegram_private_note(root, scope, safe_note):
        if text.strip() != safe_note:
            return "已保存脱敏后的私聊记忆；它替换之前保存的那一条。"
        return "已保存这条私聊记忆；它替换之前保存的那一条。"
    return "暂时无法保存私聊记忆，请稍后重试。"


class TelegramPrivateTextPilot:
    """Compose identity, tools, notices and delivery only when explicitly called.

    Authorization must be reevaluated using current platform mapping, private
    switch, guest policy and any pilot gates on each call. No default model,
    global instance, or matcher registration is provided. Only a separately
    configured memory command may persist a user-supplied note.
    """

    def __init__(  # noqa: PLR0913 - independent optional stores
        self,
        *,
        authorize: Callable[
            [Bot, PrivateMessageEvent], Awaitable[TelegramPrivateAgentIdentity | None]
        ],
        complete: TelegramCompletion | None,
        tools: Iterable[PrivateTool],
        profile_root: Path | None = None,
        agenda_root: Path | None = None,
        memory_root: Path | None = None,
    ) -> None:
        self._authorize = authorize
        self._complete = complete
        self._tools = tuple(tools)
        self._profile_root = profile_root
        self._agenda_root = agenda_root
        self._memory_root = memory_root
        self._history = TelegramPrivateTextHistory()
        self._active: set[tuple[int, int]] = set()

    def accepts_text(self, text: str) -> bool:
        """Accept ordinary text or expressly configured local commands."""
        stripped = text.strip()
        return (
            not stripped.startswith("/")
            or stripped == _RETRY_COMMAND
            or (
                self._agenda_root is not None
                and (
                    stripped == _AGENDA_COMMAND
                    or stripped.split(maxsplit=1)[:1] == [TASK_COMMAND]
                )
            )
            or (self._memory_root is not None and _memory_command(stripped) is not None)
        )

    async def handle(
        self,
        bot: Bot,
        event: object,
        *,
        now: datetime,
        reserved_for_legacy: Callable[[], bool] | None = None,
    ) -> tuple[str, ...] | None:
        """Handle private text, leaving unrelated commands to their current routes."""
        if not isinstance(bot, Bot) or not isinstance(event, PrivateMessageEvent):
            return None
        incoming = incoming_from_telegram(event)
        if incoming is None or not self.accepts_text(incoming.text):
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
            return await self._reply(bot, event, incoming, now, authorize)
        finally:
            self._active.discard(scope)

    async def _reply(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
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

        local_text = incoming.text.strip()
        if local_text == _RETRY_COMMAND:
            retry_text = _quoted_retry_text(event, incoming)
            if retry_text is None:
                return await self._reply_local(
                    bot, incoming, key, same_authorized_actor, _RETRY_HELP
                )
            incoming = replace(incoming, text=retry_text)
        elif local_text.startswith("/"):
            return await self._handle_local(
                bot, incoming, key, same_authorized_actor, text=local_text, now=now
            )
        return await self._reply_text(bot, incoming, key, now, same_authorized_actor)

    async def _reply_text(
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        now: datetime,
        same_authorized_actor: Callable[[], Awaitable[bool]],
    ) -> tuple[str, ...] | None:
        reply_length = None
        if self._profile_root is not None and self._complete is not None:
            reply_length = await asyncio.to_thread(
                load_telegram_reply_length,
                self._profile_root,
                key,
            )
            if not await same_authorized_actor():
                self._history.clear_scope(key.bot_id, incoming.sender)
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
            self._history.clear_scope(key.bot_id, incoming.sender)
            return None
        return await self._deliver_result(
            bot, incoming, key, result, same_authorized_actor
        )

    async def _handle_local(  # noqa: PLR0913 - explicitly scoped command
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        still_allowed: Callable[[], Awaitable[bool]],
        *,
        text: str,
        now: datetime,
    ) -> tuple[str, ...] | None:
        if text == _AGENDA_COMMAND and self._agenda_root is not None:
            notice = await asyncio.to_thread(
                format_telegram_private_agenda, self._agenda_root, key
            )
        elif self._agenda_root is not None and text.split(maxsplit=1)[:1] == [
            TASK_COMMAND
        ]:
            if not await still_allowed():
                self._history.clear_scope(key.bot_id, key.actor.user)
                return None
            notice = await asyncio.to_thread(
                update_telegram_tasks, self._agenda_root, key, now, text
            )
        elif self._memory_root is not None and (command := _memory_command(text)):
            if not await still_allowed():
                self._history.clear_scope(key.bot_id, key.actor.user)
                return None
            notice = await asyncio.to_thread(
                _memory_notice, self._memory_root, key, *command
            )
        else:
            return None
        return await self._reply_local(bot, incoming, key, still_allowed, notice)

    async def _reply_local(
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        still_allowed: Callable[[], Awaitable[bool]],
        notice: str,
    ) -> tuple[str, ...] | None:
        if not await still_allowed():
            self._history.clear_scope(key.bot_id, key.actor.user)
            return None
        outbound = TelegramTextOutbound(bot)
        try:
            sent = await outbound.send_guarded_private_text(
                OutboundText(incoming.chat, notice), before_attempt=still_allowed
            )
        except TelegramOutboundAuthorizationError:
            self._history.clear_scope(key.bot_id, key.actor.user)
            return None
        return (sent,)

    async def _deliver_result(
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        result: TelegramTextTurnResult,
        still_allowed: Callable[[], Awaitable[bool]],
    ) -> tuple[str, ...] | None:
        outbound = TelegramTextOutbound(bot)
        try:
            if result.text:
                sent = await outbound.send_private_markdown(
                    OutboundText(incoming.chat, result.text),
                    before_attempt=still_allowed,
                )
                if sent:
                    self._history.record_delivered(key, incoming.text, result.text)
                return sent
            if result.notice:
                content = (
                    f"{result.notice} {_RETRY_HELP}"
                    if result.suggest_retry
                    else result.notice
                )
                notice = await outbound.send_guarded_private_text(
                    OutboundText(incoming.chat, content),
                    before_attempt=still_allowed,
                )
                return (notice,)
        except TelegramOutboundAuthorizationError:
            # Partial text is not a completed turn and never enters history.
            self._history.clear_scope(key.bot_id, key.actor.user)
        return None


def build_telegram_private_text_pilot(  # noqa: PLR0913 - explicit optional pilot dependencies
    *,
    settings: Callable[[], TelegramPrivatePilotSettings],
    session: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    guest_allowed: Callable[[TelegramPrivateAgentIdentity], Awaitable[bool]],
    complete: TelegramCompletion | None,
    tools: Iterable[PrivateTool],
    profile_root: Path | None = None,
    agenda_root: Path | None = None,
    memory_root: Path | None = None,
) -> TelegramPrivateTextPilot:
    """Compose the explicit pilot with fresh settings and a short-lived read session.

    The caller chooses the guest policy and supplies the completion; this
    function doesn't register a matcher or enable the pilot. An optional
    trusted profile root supplies only a fixed reply-length preference. A separate
    agenda root enables local agenda reads. An optional memory root enables an
    explicit private note without a model. Sessions last one check.
    A runtime caller can build each settings snapshot with
    TelegramPrivatePilotSettings.from_enrollment; no WebUI guest credential
    or QQ state is used to authorize a Telegram actor.
    """

    async def authorize(
        bot: Bot, event: PrivateMessageEvent
    ) -> TelegramPrivateAgentIdentity | None:
        snapshot = settings()
        if not snapshot.active:
            return None
        try:
            async with session() as db:
                actor = await authorize_telegram_private_pilot(
                    bot,
                    event,
                    db,
                    settings=snapshot,
                    guest_allowed=guest_allowed,
                )
            return actor if snapshot == settings() else None
        except SQLAlchemyError:
            return None

    return TelegramPrivateTextPilot(
        authorize=authorize,
        complete=complete,
        tools=tools,
        profile_root=profile_root,
        agenda_root=agenda_root,
        memory_root=memory_root,
    )
