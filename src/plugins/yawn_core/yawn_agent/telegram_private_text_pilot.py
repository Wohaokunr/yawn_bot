"""Explicit Telegram text pilot; not registered as a normal message handler."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.private_chat_bridge import private_turn_lock
from src.yawn_binding import binding_command

from . import private_memory
from . import telegram_private_affinity_actions as affinity_actions
from .account_binding import Owner, handle_binding
from .private_schedule_tool import scoped_schedule_preview
from .private_sticker_tool import (
    explicit_private_sticker_query,
    scoped_sticker_search,
    scoped_sticker_search_enabled,
)
from .private_tools import TOOLS_BY_NAME, ScopedPrivateLeaf
from .private_web_scope import telegram_private_web_scope
from .progress_notice import scoped_sandbox_progress_sender
from .telegram_private_agenda import (
    TASK_COMMAND,
    add_telegram_private_todo,
    explicit_telegram_todo_title,
    format_telegram_private_agenda,
    telegram_todo_command,
    update_telegram_tasks,
)
from .telegram_private_artifacts import (
    send_background_artifact,
    send_requested_workspace_file,
    telegram_private_artifact_sender,
)
from .telegram_private_attachment_export import (
    TelegramAttachmentExportNotice,
    _original,
)
from .telegram_private_auto_sticker import TelegramAutoSticker
from .telegram_private_background_tasks import (
    DateTaskInbox,
    is_date_confirmation,
    is_task_command,
)
from .telegram_private_countdowns import (
    handle_telegram_countdown,
    is_countdown_command,
)
from .telegram_private_file_organizer import OPERATIONS as FILE_OPERATIONS
from .telegram_private_file_organizer import workspace_transfer
from .telegram_private_history import TelegramPrivateTextHistory, TelegramTextHistoryKey
from .telegram_private_media_turn import (
    TelegramMediaReply,
    TelegramPrivateMediaTurn,
    private_media_input,
)
from .telegram_private_memory_lifecycle import (
    MemoryActions,
    MemoryTurn,
    lifecycle_command,
)
from .telegram_private_outbound_turn import (
    ALBUM_COMMAND,
    parse_outbound_command,
    send_private_reply_output,
)
from .telegram_private_personal import (
    PersonalTools,
    group_choices_for,
    group_target_for,
    personal_fact_request,
)
from .telegram_private_pilot_gate import authorize_telegram_private_pilot
from .telegram_private_profile import (
    handle_telegram_chat_prefs,
    is_chat_prefs_command,
    is_persona_preset_command,
    is_reply_length_command,
    load_telegram_private_note,
    load_telegram_turn_profile,
    update_telegram_persona_preset,
    update_telegram_reply_length,
    valid_telegram_private_note,
    write_telegram_private_note,
)
from .telegram_private_sandbox_inbox import (
    SANDBOX_INBOX_COMMAND,
    put_telegram_private_document_in_inbox,
)
from .telegram_private_sticker_choices import (
    CHOICE_COMMANDS,
    TelegramStickerChoices,
    explicit_vision,
    private_sticker_request,
)
from .telegram_private_sticker_intake import (
    COLLECT_STICKER_COMMAND,
    collect_telegram_private_sticker,
)
from .telegram_private_sticker_tool_send import (
    explicit_private_sticker_send,
    private_sticker_owner_leaf,
    private_sticker_send_leaf,
)
from .telegram_private_text_turn import (
    is_bounded_telegram_text,
    run_telegram_private_text_with_history,
)
from .telegram_private_workspace_commands import (
    HELP as WORKSPACE_HELP,
)
from .telegram_private_workspace_commands import (
    is_workspace_command,
    workspace_command,
    workspace_delete,
    workspace_view,
)
from .telegram_web_login import (
    is_login_request,
    send_telegram_web_code,
    telegram_space_address,
)
from .tool_args import ERROR_DUPLICATE, ERROR_INVALID_ARGS, ERROR_PERMISSION, ToolError
from .tool_handlers.affinity import explicit_private_bag, scoped_affinity_catalog

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from contextlib import AbstractAsyncContextManager
    from datetime import datetime
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .private_delivery import NativeArtifactReceipt, OutItem
    from .private_tools import PrivateTool
    from .telegram_private_agent_identity import TelegramPrivateAgentIdentity
    from .telegram_private_pilot_gate import TelegramPrivatePilotSettings
    from .telegram_private_text_turn import TelegramCompletion, TelegramTextTurnResult

_MAX_ACTIVE = 64
_MEDIA_PREP_TIMEOUT = 75.0
_MAX_BOT_ID_DIGITS = 16
_AGENDA_COMMAND = "/我的日程"
_READ_NOTE = "/我的记忆"
_SAVE_NOTE = "/记住"
_CLEAR_NOTE = "/忘记"
_RETRY_COMMAND = "/重试"
_RETRY_HELP = "请回复你在本私聊里发送的原始纯文字消息，并发送 /重试。"


def _valid_bot_id(bot_id: str) -> bool:
    return (
        0 < len(bot_id) <= _MAX_BOT_ID_DIGITS
        and bot_id.isascii()
        and bot_id.isdecimal()
        and not bot_id.startswith("0")
    )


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


def telegram_note_scope(bot_id: int) -> str:
    """Fit the already validated 16-digit Bot identity into AgentMemory.scope."""
    return f"tg{bot_id:014x}"


async def _memory_notice(
    db: AsyncSession,
    root: Path,
    scope: TelegramTextHistoryKey,
    command: tuple[str, str],
    now: datetime,
) -> str:
    action, text = command
    owner = scope.actor.storage_user_id
    memory_scope = telegram_note_scope(scope.bot_id)
    if action == _READ_NOTE:
        rows = await private_memory.list_facts(
            db, owner, now=now, memory_scope=memory_scope
        )
        note = next(
            (
                r.content
                for r in rows
                if r.memory_key == private_memory.EXPLICIT_NOTE_KEY
            ),
            None,
        )
        if note is None:
            note = await asyncio.to_thread(load_telegram_private_note, root, scope)
        return f"你的私聊记忆：{note}" if note is not None else "没有可读取的私聊记忆。"
    if action == _CLEAR_NOTE:
        await private_memory.forget(
            db, owner, key=private_memory.EXPLICIT_NOTE_KEY, memory_scope=memory_scope
        )
        if not await asyncio.to_thread(write_telegram_private_note, root, scope, None):
            return "暂时无法清除旧的私聊记忆，请稍后重试。"
        await db.commit()
        return "私聊记忆已清除。"
    if not valid_telegram_private_note(text):
        return "用法：/记住 一行文字（最多 240 字）。"
    try:
        saved = await private_memory.remember(
            db,
            owner,
            private_memory.EXPLICIT_NOTE_KEY,
            text,
            now=now,
            memory_scope=memory_scope,
        )
    except ValueError:
        return "这条内容不适合保存为记忆；原有记忆未更改。"
    await db.commit()
    legacy_cleared = await asyncio.to_thread(
        write_telegram_private_note, root, scope, None
    )
    notice = (
        "已保存脱敏后的私聊记忆；它替换之前保存的那一条。"
        if text.strip() != saved["content"]
        else "已保存这条私聊记忆；它替换之前保存的那一条。"
    )
    return notice if legacy_cleared else f"{notice} 旧文件未能清理。"


@dataclass(slots=True, repr=False)
class _AuthorizedTodoAdd:
    root: Path
    key: TelegramTextHistoryKey
    now: datetime
    message_id: int
    title: str
    still_allowed: Callable[[], Awaitable[bool]]
    receipt: int | None = field(default=None, init=False)
    attempted: bool = field(default=False, init=False)
    replayed: bool = field(default=False, init=False)

    async def __call__(self, args: dict[str, Any]) -> dict[str, Any]:
        if args["content"] != self.title:
            msg = "只能使用当前消息明确提供的待办标题。"
            raise ToolError(msg, code=ERROR_INVALID_ARGS)
        if self.attempted:
            msg = "这条消息只允许尝试添加一条待办。"
            raise ToolError(msg, code=ERROR_DUPLICATE)
        if not await self.still_allowed():
            msg = "当前私聊授权已失效。"
            raise ToolError(msg, code=ERROR_PERMISSION)
        self.attempted = True
        try:
            # A bounded local commit cannot outlive a cancelled turn.
            self.receipt = add_telegram_private_todo(
                self.root, self.key, self.now, args, source_message_id=self.message_id
            )
        except ToolError as exc:
            self.replayed = exc.code == ERROR_DUPLICATE
            raise
        return {"added": {"id": self.receipt}}

    def notice(self) -> str:
        if self.receipt is not None:
            return f"已添加待办 #{self.receipt}。"
        if self.replayed:
            return "这条消息已经添加过待办，没有重复添加。"
        return "这条待办未添加。可以用 /待办 添加 内容。"


class TelegramPrivateTextPilot:
    """Compose identity, tools, notices and delivery only when explicitly called.

    Authorization must be reevaluated using current platform mapping, private
    switch, guest policy and any pilot gates on each call. No default model,
    global instance, or matcher registration is provided. Persistent notes
    and todos use their existing optional, private stores.
    """

    def __init__(  # noqa: PLR0913 - independent optional stores
        self,
        *,
        authorize: Callable[
            [Bot, PrivateMessageEvent], Awaitable[TelegramPrivateAgentIdentity | None]
        ],
        authorize_in_session: Callable[
            [Bot, PrivateMessageEvent, AsyncSession],
            Awaitable[TelegramPrivateAgentIdentity | None],
        ]
        | None = None,
        complete: TelegramCompletion | None,
        tools: Iterable[PrivateTool],
        session: Callable[[], AbstractAsyncContextManager[AsyncSession]],
        media_enabled: Callable[[], bool],
        outbound_enabled: Callable[[], bool],
        documents_enabled: Callable[[], bool] = lambda: False,
        vision_enabled: Callable[[], bool] = lambda: False,
        sandbox_inbox_enabled: Callable[[], bool] = lambda: False,
        sandbox_tools_enabled: Callable[[TelegramTextHistoryKey], bool] = lambda _key: (
            False
        ),
        sandbox_execution_enabled: Callable[
            [TelegramTextHistoryKey], bool
        ] = lambda _key: False,
        sticker_intake_enabled: Callable[[], bool] = lambda: False,
        auto_sticker_enabled: Callable[[], bool] = lambda: False,
        profile_root: Path | None = None,
        agenda_root: Path | None = None,
        memory_root: Path | None = None,
        reminders_root: Callable[[], Path | None] = lambda: None,
        tasks_root: Callable[[], Path | None] = lambda: None,
        web_daily: Callable[[], int] = lambda: 0,
        enrolled: Callable[[TelegramTextHistoryKey], bool] = lambda _key: False,
    ) -> None:
        self._authorize = authorize
        self._authorize_in_session = authorize_in_session
        self._complete = complete
        self._tools = tuple(tools)
        self._session = session
        self._media_enabled = media_enabled
        self._media = TelegramPrivateMediaTurn(
            outbound_enabled, documents_enabled, vision_enabled
        )
        self._outbound_enabled = outbound_enabled
        self._sandbox_inbox_enabled = sandbox_inbox_enabled
        self._sandbox_tools_enabled = sandbox_tools_enabled
        self._sandbox_execution_enabled = sandbox_execution_enabled
        self._sticker_intake_enabled = sticker_intake_enabled
        self._sticker_choices = TelegramStickerChoices()
        self._vision_enabled = vision_enabled
        self._auto_sticker_enabled = auto_sticker_enabled
        self._profile_root = profile_root
        self._agenda_root = agenda_root
        self._memory_root = memory_root
        self._reminders_root = reminders_root
        self._tasks_root = tasks_root
        self._web_daily = web_daily
        self._enrolled = enrolled
        self._history = TelegramPrivateTextHistory()
        self._memory_actions = MemoryActions()
        self._active: set[tuple[int, int]] = set()

    def record_handoff_delivery(
        self, key: TelegramTextHistoryKey, notice: str, reply: str,
    ) -> None:
        """Keep an already verified opening in the normal scoped conversation."""
        self._history.retain_authorized_mapping(key)
        self._history.record_delivered(key, notice, reply)

    def accepts_text(self, text: str) -> bool:
        """Accept ordinary text or expressly configured local commands."""
        from .telegram_private_reminders import is_reminder_command

        stripped = text.strip()
        return (
            not stripped.startswith("/")
            or stripped
            in {
                affinity_actions.CONFIRM,
                affinity_actions.CANCEL,
                affinity_actions.CHECK,
                *affinity_actions.MOMENT_PREFS,
            }
            or stripped == _RETRY_COMMAND
            or (
                self._tasks_root() is not None
                and (is_date_confirmation(stripped) or is_task_command(stripped))
            )
            or (is_reminder_command(stripped) and self._reminders_root() is not None)
            or (
                self._profile_root is not None
                and (
                    is_reply_length_command(stripped)
                    or is_countdown_command(stripped)
                    or is_persona_preset_command(stripped)
                    or is_chat_prefs_command(stripped)
                )
            )
            or (stripped == SANDBOX_INBOX_COMMAND and self._sandbox_inbox_enabled())
            or is_workspace_command(stripped)
            or (is_login_request(stripped) and telegram_space_address() is not None)
            or (
                self._sticker_intake_enabled()
                and stripped.split(maxsplit=1)[:1] == [COLLECT_STICKER_COMMAND]
            )
            or (
                self._outbound_enabled()
                and (command := parse_outbound_command(stripped)) is not None
                and (command[0] != ALBUM_COMMAND or self._media_enabled())
            )
            or (
                self._agenda_root is not None
                and (
                    stripped == _AGENDA_COMMAND
                    or stripped.split(maxsplit=1)[:1] == [TASK_COMMAND]
                    or telegram_todo_command(stripped) is not None
                )
            )
            or (
                self._memory_root is not None
                and (
                    binding_command(stripped)
                    or _memory_command(stripped) is not None
                    or lifecycle_command(stripped)
                )
            )
        )

    def _select_incoming(self, event: PrivateMessageEvent) -> IncomingMessage | None:
        incoming = incoming_from_telegram(event)
        if incoming is not None:
            return incoming if self.accepts_text(incoming.text) else None
        return private_media_input(event) if self._media_enabled() else None

    def accepts_event(self, event: PrivateMessageEvent) -> bool:
        return self._select_incoming(event) is not None

    async def _handle_media(
        self,
        bot: Bot,
        incoming: IncomingMessage,
        event: PrivateMessageEvent,
        now: datetime,
        authorize: Callable[[], Awaitable[TelegramPrivateAgentIdentity | None]],
    ) -> tuple[str, ...] | None:
        bot_id = int(bot.self_id)
        actor = await authorize()
        if actor is None or actor.user != incoming.sender:
            self._media.album_export.clear_scope(bot_id, incoming.sender)
            self._sticker_choices.clear_scope(bot_id, incoming.sender)
            self._memory_actions.clear(bot_id, incoming.sender)
            return None
        key = TelegramTextHistoryKey(bot_id, actor)
        self._history.retain_authorized_mapping(key)
        self._media.album_export.retain_authorized_mapping(key)
        self._sticker_choices.clear_scope(bot_id, incoming.sender, keep=key)

        async def still_allowed() -> bool:
            return self._media_enabled() and await authorize() == actor

        if self._complete is None and (
            event.media_group_id is None or not self._outbound_enabled()
        ):
            return await self._reply_local(
                bot, incoming, key, still_allowed, "私聊 Agent 暂时不可用。"
            )
        try:
            result = await asyncio.wait_for(
                self._media.prepare(
                    bot,
                    event,
                    incoming,
                    still_allowed,
                    owner=key,
                    describe=self._complete is not None,
                ),
                timeout=_MEDIA_PREP_TIMEOUT,
            )
        except asyncio.TimeoutError:
            result = TelegramMediaReply(notice="附件读取超时，请稍后再试。")
        if result.notice is not None:
            return await self._reply_local(
                bot, incoming, key, still_allowed, result.notice
            )
        async with private_turn_lock(key):
            if not result.text or not await still_allowed():
                return None
            response = await run_telegram_private_text_with_history(
                key,
                self._history,
                result.text,
                (),
                now=now,
                complete=self._complete,
                may_use_tools=still_allowed,
            )
            if response.authorization_lost:
                return None
            # Use the normal formatter without retaining any media-derived text.
            visible = replace(response, suggest_retry=False)
            return await self._deliver_result(
                bot, incoming, key, visible, still_allowed, remember=False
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
        incoming = self._select_incoming(event)
        if incoming is None:
            return None
        bot_id = bot.self_id
        if not _valid_bot_id(bot_id):
            return None

        async def authorize() -> TelegramPrivateAgentIdentity | None:
            if reserved_for_legacy is not None and reserved_for_legacy():
                return None
            actor = await self._authorize(bot, event)
            reserved = reserved_for_legacy is not None and reserved_for_legacy()
            return None if reserved else actor

        async def respond(message: IncomingMessage) -> tuple[str, ...] | None:
            if message.attachments:
                return await self._handle_media(bot, message, event, now, authorize)
            return await self._reply(bot, event, message, now, authorize)

        # Album parts must reach the bounded coalescer concurrently.
        if incoming.attachments and event.media_group_id is not None:
            return await respond(incoming)

        scope = (int(bot_id), event.chat.id)
        if scope in self._active or len(self._active) >= _MAX_ACTIVE:
            return None
        self._active.add(scope)
        try:
            return await respond(incoming)
        finally:
            self._active.discard(scope)

    async def _reply(  # noqa: C901, PLR0911, PLR0912, PLR0915 - scoped commands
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
            self._media.album_export.clear_scope(bot_id, incoming.sender)
            self._sticker_choices.clear_scope(bot_id, incoming.sender)
            self._memory_actions.clear(bot_id, incoming.sender)
            return None
        key = TelegramTextHistoryKey(bot_id, actor)
        self._history.retain_authorized_mapping(key)
        self._media.album_export.retain_authorized_mapping(key)
        self._sticker_choices.clear_scope(bot_id, incoming.sender, keep=key)

        async def same_authorized_actor() -> bool:
            current = await authorize() == actor
            if not current:
                self._sticker_choices.clear_scope(bot_id, incoming.sender)
                self._memory_actions.clear(bot_id, incoming.sender)
            return current

        from .telegram_private_reminders import is_reminder_command

        local_text = incoming.text.strip()
        if self._memory_root is not None and binding_command(local_text):
            if (
                incoming.forwarded
                or not _original(event)
                or getattr(event, "edit_date", None) is not None
                or event.reply_to_message is not None
                or self._authorize_in_session is None
                or not self._enrolled(key)
                or incoming.chat != actor.user
            ):
                return None
            async with private_turn_lock(key), self._session() as db:
                if await self._authorize_in_session(bot, event, db) != actor:
                    return None
                notice = await handle_binding(
                    db,
                    Owner.telegram(
                        actor.storage_user_id, actor.user.platform_id, bot_id
                    ),
                    local_text,
                )
            return await self._reply_local(
                bot, incoming, key, same_authorized_actor, notice
            )
        if self._memory_root is not None and lifecycle_command(local_text):
            if (
                incoming.forwarded or self._authorize_in_session is None
                or not self._enrolled(key)
            ):
                return None

            async def memory_actor(db: AsyncSession) -> bool:
                return (
                    self._authorize_in_session is not None and self._enrolled(key)
                    and await self._authorize_in_session(bot, event, db) == actor
                )

            async def memory_notice(
                notice: str, valid: Callable[[], Awaitable[bool]]
            ) -> tuple[str, ...] | None:
                return await self._reply_local(bot, incoming, key, valid, notice)

            turn = MemoryTurn(
                bot, event, key, self._memory_root, self._history, self._session,
                same_authorized_actor, memory_actor,
            )
            async with private_turn_lock(key):
                return await self._memory_actions.handle(
                    turn, local_text, memory_notice
                )
        affinity_confirmation = local_text in {
            affinity_actions.CONFIRM, affinity_actions.CANCEL, affinity_actions.CHECK,
            *affinity_actions.MOMENT_PREFS,
        }
        action = affinity_actions.literal_action(local_text)
        if affinity_confirmation or action is not None:
            if (
                not _original(event) or getattr(event, "edit_date", None) is not None
                or event.message_id <= 0 or incoming.forwarded
                or not self._enrolled(key) or incoming.chat != actor.user
                or self._authorize_in_session is None
                or not any(t.name == "affinity" for t in self._tools)
            ):
                return None

            async def current(db: AsyncSession) -> bool:
                return (
                    self._authorize_in_session is not None
                    and await self._authorize_in_session(bot, event, db) == actor
                )

            owner = PersonalTools(
                key, incoming, self._session, current,
                group_target=lambda: group_target_for(bot),
                group_choices=lambda: group_choices_for(bot),
                enrolled=lambda: self._enrolled(key), organizer_original=True,
                profile_root=self._profile_root,
            )

            async def deliver_preview(
                notice: str, valid: Callable[[], Awaitable[bool]]
            ) -> tuple[str, ...] | None:
                async def guard() -> bool:
                    return await same_authorized_actor() and await valid()

                return await self._reply_local(bot, incoming, key, guard, notice)

            async with private_turn_lock(key):
                if not await same_authorized_actor():
                    return None
                if action is not None:
                    return await affinity_actions.propose(
                        owner, action, self._tools, now, self._complete, deliver_preview
                    )
                notice = await affinity_actions.confirm(event, owner, now)
                return await self._reply_local(
                    bot, incoming, key, same_authorized_actor, notice
                )
        task_port = None
        confirmed = asyncio.Event()
        confirmation_received = False
        if (root := self._tasks_root()) is not None and (
            _original(event)
            and getattr(event, "edit_date", None) is None
            and event.message_id > 0
            and not incoming.forwarded
            and incoming.chat == actor.user
        ):

            async def can_use_tasks() -> bool:
                return self._tasks_root() == root and await same_authorized_actor()

            async def can_use_workspace() -> bool:
                return (
                    self._sandbox_tools_enabled(key) and await same_authorized_actor()
                )

            async def can_use_task_computer() -> bool:
                return self._sandbox_execution_enabled(key) and await can_use_tasks()

            task_web_daily = self._web_daily()

            async def can_use_task_web() -> bool:
                return self._web_daily() == task_web_daily > 0 and await can_use_tasks()

            async def can_report_task() -> bool:
                return self._outbound_enabled() and await can_use_tasks()

            async def report_task(notice: str) -> None:
                await confirmed.wait()
                if not confirmation_received or not await can_report_task():
                    return
                try:
                    await self._reply_local(bot, incoming, key, can_report_task, notice)
                except (OSError, TelegramAdapterException):
                    # A missing notification never changes the saved task result.
                    return

            task_port = DateTaskInbox(
                root,
                key,
                event.message_id,
                local_text,
                now,
                can_use_tasks,
                complete=self._complete,
                workspace_allowed=can_use_workspace,
                computer_allowed=can_use_task_computer,
                agenda_root=self._agenda_root,
                notes_root=lambda: self._profile_root,
                web_scope=telegram_private_web_scope(
                    key, task_web_daily, can_use_task_web,
                ),
                report_state=report_task if self._outbound_enabled() else None,
            )
        if is_date_confirmation(local_text) or is_task_command(local_text):
            if task_port is None:
                return None
            if ident := task_port.requested_artifact:
                return await self._reply_task_artifact(bot, incoming, task_port, ident)
            try:
                notice = await (
                    task_port.confirm() if is_date_confirmation(local_text)
                    else task_port.command()
                )
            except (OSError, ValueError):
                notice = "后台任务记录暂时不可用，未确认新任务。"
            try:
                receipt = await self._reply_local(
                    bot, incoming, key, task_port.result_is_current, notice
                )
                sent_id = receipt[0] if receipt else ""
                confirmation_received = sent_id.isascii() and sent_id.isdecimal() and (
                    not sent_id.startswith("0")
                )
                return receipt
            finally:
                confirmed.set()
        if is_reminder_command(local_text):
            return await self._reply_reminder(
                bot,
                event,
                incoming,
                key,
                now=now,
                same_authorized_actor=same_authorized_actor,
            )
        if (
            is_reply_length_command(local_text) or is_countdown_command(local_text)
            or is_persona_preset_command(local_text)
            or is_chat_prefs_command(local_text)
        ):
            profile_root = self._profile_root
            if (
                profile_root is None
                or not _original(event)
                or incoming.forwarded
                or getattr(event, "edit_date", None) is not None
                or not await same_authorized_actor()
            ):
                return None
            if is_countdown_command(local_text):
                notice = await asyncio.to_thread(
                    handle_telegram_countdown, profile_root, key, local_text,
                    event.message_id, now,
                )
            elif is_chat_prefs_command(local_text):
                notice = await asyncio.to_thread(
                    handle_telegram_chat_prefs, profile_root, key, local_text,
                    event.message_id,
                )
            elif is_persona_preset_command(local_text):
                notice = await asyncio.to_thread(
                    update_telegram_persona_preset, profile_root, key, local_text,
                    event.message_id,
                )
            else:
                notice = await asyncio.to_thread(
                    update_telegram_reply_length, profile_root, key, local_text,
                    event.message_id,
                )
            return await self._reply_local(
                bot, incoming, key, same_authorized_actor, notice
            )
        if is_login_request(local_text):
            if (
                not _original(event) or incoming.forwarded
                or getattr(event, "edit_date", None) is not None
            ):
                return None
            return await send_telegram_web_code(
                bot, key, event=event, text=local_text,
                before_attempt=same_authorized_actor,
            )
        if local_text.split(maxsplit=1)[:1] == [COLLECT_STICKER_COMMAND]:

            async def can_collect() -> bool:
                return self._sticker_intake_enabled() and await same_authorized_actor()

            if local_text in CHOICE_COMMANDS:
                if not await can_collect():
                    return None
                notice = self._sticker_choices.command(key, event, incoming)
            else:
                notice = await collect_telegram_private_sticker(
                    bot, event, key, before_attempt=can_collect
                )
            return (
                await self._reply_local(bot, incoming, key, can_collect, notice)
                if notice is not None
                else None
            )
        if (
            self._agenda_root is not None
            and _original(event)
            and not incoming.forwarded
        ):
            todo_command = telegram_todo_command(local_text)
            if todo_command is not None and getattr(event, "edit_date", None) is None:
                return await self._handle_local(
                    bot,
                    incoming,
                    key,
                    same_authorized_actor,
                    event=event,
                    text=todo_command,
                    now=now,
                )
        if local_text == _RETRY_COMMAND:
            retry_text = _quoted_retry_text(event, incoming)
            if retry_text is None:
                return await self._reply_local(
                    bot, incoming, key, same_authorized_actor, _RETRY_HELP
                )
            if self._agenda_root is not None and explicit_telegram_todo_title(
                retry_text
            ):
                return await self._reply_local(
                    bot,
                    incoming,
                    key,
                    same_authorized_actor,
                    "为避免重复添加，/重试 不会重新执行待办。可以用 /待办 查看。",
                )
            if explicit_private_sticker_query(retry_text) is not None:
                return await self._reply_local(
                    bot,
                    incoming,
                    key,
                    same_authorized_actor,
                    "请重新发送你的表情包查询。",
                )
            incoming = replace(incoming, text=retry_text)
        elif local_text.startswith("/"):
            command = (
                parse_outbound_command(local_text) if self._outbound_enabled() else None
            )
            if command is not None:
                return await self._reply_outbound(
                    bot, event, key, command, same_authorized_actor
                )
            return await self._handle_local(
                bot,
                incoming,
                key,
                same_authorized_actor,
                event=event,
                text=local_text,
                now=now,
            )
        original_text = local_text != _RETRY_COMMAND and _original(event)
        todo = None
        if (
            (agenda_root := self._agenda_root) is not None
            and event.message_id > 0
            and original_text
            and (title := explicit_telegram_todo_title(local_text)) is not None
        ):
            todo = _AuthorizedTodoAdd(
                agenda_root, key, now, event.message_id, title, same_authorized_actor
            )
        turn_lock = private_turn_lock(key)
        queued = turn_lock.busy()
        async with turn_lock:
            if queued and not await same_authorized_actor():
                return None
            return await self._reply_text(
                bot,
                incoming,
                key,
                now,
                same_authorized_actor,
                todo=todo,
                task_port=task_port if original_text and todo is None else None,
                sticker_event=event if original_text else None,
                sticker_query=explicit_private_sticker_query(local_text)
                if original_text
                else None,
            )

    async def _reply_reminder(  # noqa: PLR0913 - original event and authorization
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        *,
        now: datetime,
        same_authorized_actor: Callable[[], Awaitable[bool]],
    ) -> tuple[str, ...] | None:
        from .telegram_private_reminders import handle_telegram_private_reminder

        root = self._reminders_root()
        if (
            root is None
            or not _original(event)
            or incoming.forwarded
            or getattr(event, "edit_date", None) is not None
        ):
            return None

        async def can_set_reminder() -> bool:
            return self._reminders_root() == root and await same_authorized_actor()

        if not await can_set_reminder():
            return None
        notice = handle_telegram_private_reminder(
            root, key, incoming.text.strip(), event.message_id, now,
            worker_enabled=self._tasks_root() is not None,
            agenda_enabled=self._agenda_root is not None,
            notes_enabled=self._profile_root is not None,
            web_enabled=self._web_daily() > 0,
            workspace_enabled=self._sandbox_tools_enabled(key),
            computer_enabled=self._sandbox_execution_enabled(key),
        )
        return await self._reply_local(bot, incoming, key, can_set_reminder, notice)

    async def _reply_text(  # noqa: C901, PLR0913, PLR0915 - bound private tool ports
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        now: datetime,
        same_authorized_actor: Callable[[], Awaitable[bool]],
        *,
        todo: _AuthorizedTodoAdd | None = None,
        task_port: DateTaskInbox | None = None,
        sticker_query: str | None = None,
        sticker_event: PrivateMessageEvent | None = None,
    ) -> tuple[str, ...] | None:
        turn_profile = None
        if self._profile_root is not None and self._complete is not None:
            turn_profile = await asyncio.to_thread(
                load_telegram_turn_profile,
                self._profile_root,
                key,
            )
            if not await same_authorized_actor():
                self._history.clear_scope(key.bot_id, incoming.sender)
                return None

        async def allow_sandbox_tools() -> bool:
            return self._sandbox_tools_enabled(key) and await same_authorized_actor()

        async def can_execute() -> bool:
            return (
                not incoming.forwarded
                and self._sandbox_execution_enabled(key)
                and await allow_sandbox_tools()
            )

        verified_run: dict[str, Any] | None = None

        def record_receipt(receipt: dict[str, Any] | None) -> None:
            nonlocal verified_run
            verified_run = receipt

        async def current_scope() -> TelegramTextHistoryKey | None:
            return key if await same_authorized_actor() else None

        async def affinity_catalog(args: dict[str, Any]) -> dict[str, Any]:
            async with self._session() as db:
                return await scoped_affinity_catalog(
                    db, key, args, current_scope=current_scope, today=now.date(),
                    allow_bag=(
                        sticker_event is not None
                        and getattr(sticker_event, "edit_date", None) is None
                        and not incoming.forwarded
                        and explicit_private_bag(incoming.text)
                    ),
                )

        async def preview_schedule(args: dict[str, Any]) -> dict[str, Any]:
            return await scoped_schedule_preview(
                key, args, now=now, current_scope=current_scope
            )

        sticker_lookup = (
            sticker_query is not None
            and self._outbound_enabled()
            and scoped_sticker_search_enabled()
        )

        async def allow_sticker_lookup() -> bool:
            return (
                self._outbound_enabled()
                and scoped_sticker_search_enabled()
                and await same_authorized_actor()
            )

        async def search_stickers(args: dict[str, Any]) -> dict[str, Any]:
            if args["query"] != sticker_query:
                msg = "只能查询这条消息明确指定的表情关键词。"
                raise ToolError(msg, code=ERROR_INVALID_ARGS)

            async def current_scope() -> TelegramTextHistoryKey | None:
                return key if await allow_sticker_lookup() else None

            return await scoped_sticker_search(key, args, current_scope=current_scope)

        sticker_send = (
            explicit_private_sticker_send(incoming.text)
            if sticker_event is not None and not incoming.forwarded
            else None
        )

        from .telegram_private_group_recent import explicit_group_recent
        from .telegram_private_relay import (
            private_bridge_leaves,
            private_group_recent_scope,
        )

        digest_request = (
            sticker_event is not None
            and not incoming.forwarded
            and explicit_group_recent(incoming.text)
        )
        digest_scope = (
            await private_group_recent_scope(bot, sticker_event)
            if digest_request and sticker_event is not None else None
        )

        from .telegram_private_reminders import (
            is_telegram_schedule_draft,
            preview_telegram_schedule_draft,
            telegram_schedule_draft_properties,
        )

        draft_requested = (
            sticker_event is not None
            and getattr(sticker_event, "edit_date", None) is None
            and not incoming.forwarded and is_telegram_schedule_draft(incoming.text)
        )
        schedule_root = self._reminders_root() if draft_requested else None
        schedule_draft = schedule_root is not None
        draft_notice = ""

        async def allow_schedule_draft() -> bool:
            return (
                schedule_draft and schedule_root == self._reminders_root()
                and await same_authorized_actor()
            )

        async def draft_schedule(args: dict[str, Any], _ctx: Any) -> dict[str, Any]:
            nonlocal draft_notice
            if (
                schedule_root is None or sticker_event is None
                or not await allow_schedule_draft()
            ):
                msg = "当前没有可用的私聊提醒权限。"
                raise ToolError(msg, code=ERROR_PERMISSION)
            if not draft_notice:
                draft_notice = preview_telegram_schedule_draft(
                    schedule_root, key, args, now, sticker_event.message_id,
                )
            return {"preview": True, "saved": False, "note": draft_notice}

        sticker_action = (
            private_sticker_request(incoming.text)
            if sticker_event is not None and not incoming.forwarded else None
        )
        restricted_turn = (
            sticker_query is not None or sticker_send is not None
            or sticker_action is not None
            or digest_request or schedule_draft
        )

        async def allow_sticker_send() -> bool:
            return self._outbound_enabled() and await same_authorized_actor()

        auto_sticker = TelegramAutoSticker(key)
        sticker_instruction = (
            await asyncio.to_thread(auto_sticker.menu)
            if sticker_event is not None
            and todo is None
            and not restricted_turn
            and self._outbound_enabled()
            and self._auto_sticker_enabled()
            else ""
        )

        async def send_sticker(item: OutItem) -> NativeArtifactReceipt:
            assert sticker_event is not None

            async def can_send() -> bool:
                return (
                    self._outbound_enabled()
                    and self._auto_sticker_enabled()
                    and await same_authorized_actor()
                )

            return await auto_sticker.send(bot, sticker_event, item, can_send)

        async def send_sandbox_progress(text: str) -> None:
            await TelegramTextOutbound(bot).send_guarded_private_text(
                OutboundText(incoming.chat, text), before_attempt=can_execute
            )

        web_daily = self._web_daily()

        async def allow_web() -> bool:
            return self._web_daily() == web_daily > 0 and await same_authorized_actor()

        async def personal_actor(db: AsyncSession) -> bool:
            if sticker_event is None or self._authorize_in_session is None:
                return False
            return await self._authorize_in_session(bot, sticker_event, db) == key.actor

        scoped_web = (
            telegram_private_web_scope(key, web_daily, allow_web)
            if not incoming.forwarded and todo is None and not restricted_turn
            else None
        )
        scoped_leaves = (
            await private_bridge_leaves(bot, sticker_event)
            if sticker_event is not None
            and not incoming.forwarded
            and todo is None
            and not restricted_turn
            else ()
        )
        if digest_scope is not None:
            scoped_leaves += (digest_scope[0],)
        if (
            task_port is not None and sticker_send is None and sticker_action is None
            and not (digest_request or schedule_draft)
        ):
            scoped_leaves += task_port.leaves()
        if sticker_event is not None and sticker_action is not None:

            async def allow_sticker_management() -> bool:
                return (
                    self._sticker_intake_enabled()
                    and (not explicit_vision(incoming.text) or (
                        self._media_enabled() and self._vision_enabled()
                    ))
                    and await allow_sticker_lookup()
                )

            scoped_leaves += await private_sticker_owner_leaf(
                bot, sticker_event, key, sticker_action, allow_sticker_management,
                choices=self._sticker_choices,
            )
        if sticker_event is not None and sticker_send is not None:
            scoped_leaves += await private_sticker_send_leaf(
                bot, sticker_event, key, sticker_send, allow_sticker_send,
            )

        if schedule_draft:
            schedule_leaf = replace(
                TOOLS_BY_NAME["schedules"],
                description="只查本人定时 Agent；可拟定增改停等操作，不写入。",
                properties=telegram_schedule_draft_properties(),
                writes=False,
            )
            scoped_leaves += (ScopedPrivateLeaf(schedule_leaf, draft_schedule),)

        with scoped_sandbox_progress_sender(send_sandbox_progress):
            result = await run_telegram_private_text_with_history(
                key,
                self._history,
                incoming.text,
                self._tools,
                now=now,
                complete=self._complete,
                may_use_tools=same_authorized_actor,
                profile=turn_profile,
                may_use_sandbox=allow_sandbox_tools
                if self._sandbox_tools_enabled(key)
                else None,
                may_execute_sandbox=can_execute
                if todo is None and not restricted_turn
                else None,
                record_sandbox_receipt=record_receipt,
                todo_runner=todo,
                affinity_catalog_runner=affinity_catalog,
                schedule_preview_runner=preview_schedule,
                sticker_search_runner=search_stickers if sticker_lookup else None,
                sticker_instruction=sticker_instruction,
                scoped_web=scoped_web,
                personal_tools=PersonalTools(
                    key,
                    incoming,
                    self._session,
                    personal_actor,
                    group_target=lambda: group_target_for(bot),
                    group_choices=lambda: group_choices_for(bot),
                    profile_root=self._profile_root,
                    memory_enabled=self._memory_root is not None,
                    agenda_root=self._agenda_root,
                    reminders_root=self._reminders_root,
                    tasks_root=self._tasks_root,
                    retained_turns=lambda: len(self._history.prior(key)),
                    web_scope=scoped_web,
                    may_execute=can_execute
                    if self._sandbox_execution_enabled(key) else None,
                    enrolled=lambda: self._enrolled(key),
                    organizer_original=(
                        sticker_event is not None and _original(sticker_event)
                        and getattr(sticker_event, "edit_date", None) is None
                    ),
                )
                if sticker_event is not None
                and not incoming.forwarded
                and todo is None
                and not restricted_turn
                else None,
                scoped_leaves=scoped_leaves,
            )
        # Delivery already checks the current actor at the actual wire attempt.
        if result.authorization_lost:
            self._history.clear_scope(key.bot_id, incoming.sender)
            return None
        if schedule_draft:
            return await self._reply_local(
                bot, incoming, key, allow_schedule_draft,
                draft_notice or "没有生成有效的定时 Agent 预览，未保存。",
            )
        if (
            task_port is not None and task_port.goal
            and not (sticker_send or digest_request)
        ):
            return await self._reply_local(
                bot,
                incoming,
                key,
                task_port.current,
                task_port.preview or "没有生成后台任务预览，未运行任务。",
            )
        if todo is not None:
            # Use the actual receipt and keep these titles out of future context.
            return await self._reply_local(
                bot, incoming, key, same_authorized_actor, todo.notice()
            )
        async def delivery_allowed() -> bool:
            if digest_scope is not None and not await digest_scope[1]():
                return False
            if sticker_lookup:
                return await allow_sticker_lookup()
            return await same_authorized_actor()

        return await self._deliver_result(
            bot,
            incoming,
            key,
            result,
            delivery_allowed,
            remember=not digest_request and sticker_query is None
            and not personal_fact_request(incoming.text),
            send_sticker=send_sticker if sticker_instruction else None,
            send_artifact=telegram_private_artifact_sender(
                bot, incoming, key, verified_run, before_attempt=can_execute
            )
            if verified_run is not None
            else None,
        )

    async def _reply_outbound(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        key: TelegramTextHistoryKey,
        command: tuple[str, str],
        still_allowed: Callable[[], Awaitable[bool]],
    ) -> tuple[str, ...] | None:
        is_album = command[0] == ALBUM_COMMAND

        async def can_send() -> bool:
            allowed = (
                self._outbound_enabled()
                and (not is_album or self._media_enabled())
                and await still_allowed()
            )
            if is_album and not allowed:
                self._media.album_export.clear_scope(key.bot_id, key.actor.user)
            return allowed

        if not await can_send():
            return None
        try:
            if is_album:
                return await self._reply_album(bot, event, key, can_send)
            prior = self._history.prior(key)
            return await send_private_reply_output(
                bot,
                event,
                key,
                command,
                prior[-1].assistant if prior else "",
                before_attempt=can_send,
            )
        except TelegramOutboundAuthorizationError:
            self._history.clear_scope(key.bot_id, key.actor.user)
            return None

    async def _reply_album(
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        key: TelegramTextHistoryKey,
        can_send: Callable[[], Awaitable[bool]],
    ) -> tuple[str, ...] | None:
        try:
            return await self._media.album_export.send(
                bot, event, key, before_attempt=can_send
            )
        except TelegramAttachmentExportNotice as exc:
            sent = await TelegramTextOutbound(bot).send_guarded_private_text(
                OutboundText(key.actor.user, str(exc)), before_attempt=can_send
            )
            return (sent,)

    async def _handle_local(  # noqa: C901, PLR0911, PLR0913 - scoped commands
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        still_allowed: Callable[[], Awaitable[bool]],
        *,
        event: PrivateMessageEvent,
        text: str,
        now: datetime,
    ) -> tuple[str, ...] | None:
        if is_workspace_command(text):
            if (
                not _original(event) or incoming.forwarded
                or getattr(event, "edit_date", None) is not None
            ):
                return None
            return await self._reply_workspace(bot, incoming, key, text, still_allowed)
        if text == SANDBOX_INBOX_COMMAND:

            async def allow_inbox() -> bool:
                return self._sandbox_inbox_enabled() and await still_allowed()

            notice = await put_telegram_private_document_in_inbox(
                bot, event, key, before_attempt=allow_inbox
            )
            if notice is None:
                return None
            return await self._reply_local(bot, incoming, key, allow_inbox, notice)
        if text == _AGENDA_COMMAND and self._agenda_root is not None:
            notice = await asyncio.to_thread(
                format_telegram_private_agenda, self._agenda_root, key
            )
        elif (
            self._agenda_root is not None
            and text.split(maxsplit=1)[:1] == [TASK_COMMAND]
            and _original(event)
            and not incoming.forwarded
            and getattr(event, "edit_date", None) is None
        ):
            if not await still_allowed():
                self._history.clear_scope(key.bot_id, key.actor.user)
                return None
            notice = await asyncio.to_thread(
                update_telegram_tasks,
                self._agenda_root,
                key,
                now,
                text,
                source_message_id=event.message_id,
            )
        elif self._memory_root is not None and (command := _memory_command(text)):
            if not await still_allowed():
                self._history.clear_scope(key.bot_id, key.actor.user)
                return None
            try:
                async with self._session() as db:
                    notice = await _memory_notice(
                        db, self._memory_root, key, command, now
                    )
            except SQLAlchemyError:
                notice = "暂时无法访问私聊记忆，请稍后重试。"
        else:
            return None
        return await self._reply_local(bot, incoming, key, still_allowed, notice)

    async def _reply_workspace(  # noqa: C901 - scoped workspace routes
        self, bot: Bot, incoming: IncomingMessage, key: TelegramTextHistoryKey,
        text: str, still_allowed: Callable[[], Awaitable[bool]],
    ) -> tuple[str, ...] | None:
        command = workspace_command(text)

        async def current() -> bool:
            return self._sandbox_tools_enabled(key) and await still_allowed()

        if not await current():
            return None
        if command is None:
            notice = WORKSPACE_HELP
        elif command[0] in FILE_OPERATIONS or command[0] in {"删除", "确认删除"}:
            is_transfer = command[0] in FILE_OPERATIONS

            async def permission() -> bool:
                allowed = not is_transfer or self._sandbox_execution_enabled(key)
                return allowed and await current()

            async def reply(notice: str) -> tuple[str, ...] | None:
                return await self._reply_local(bot, incoming, key, permission, notice)

            async with private_turn_lock(key):
                change = workspace_transfer if is_transfer else workspace_delete
                return await change(
                    *command, key, current=permission, reply=reply,
                )
        elif command[0] != "取文件":
            notice = await workspace_view(*command, key, current=current)
        elif not self._outbound_enabled():
            notice = "当前未开启私聊文件发送。"
        else:
            async def may_send() -> bool:
                return self._outbound_enabled() and await current()

            receipt = await send_requested_workspace_file(
                bot, incoming, key, command[1], before_attempt=may_send,
            )
            if receipt.status == "confirmed" and receipt.message_id:
                return (receipt.message_id,)
            if receipt.status == "authorization_lost":
                return None
            notice = receipt.notice or "未确认文件送达，不会自动重发。"
        return await self._reply_local(bot, incoming, key, current, notice)

    async def _reply_task_artifact(
        self, bot: Bot, incoming: IncomingMessage, task: DateTaskInbox, ident: str,
    ) -> tuple[str, ...] | None:
        async def allowed() -> bool:
            return self._outbound_enabled() and await task.can_use_computer()

        async with private_turn_lock(task.key):
            if not await allowed():
                return None
            try:
                artifact = await task.artifact(ident)
            except (OSError, ValueError):
                artifact = None
            if artifact is None:
                notice = "没有可发送的本人任务附件。"
            else:
                receipt = await send_background_artifact(
                    bot, incoming, task.key, artifact, before_attempt=allowed,
                )
                if receipt.status == "confirmed" and receipt.message_id:
                    return (receipt.message_id,)
                if receipt.status == "authorization_lost":
                    return None
                notice = (
                    "未能确认附件送达，没有自动重发。请先检查聊天记录。"
                    if receipt.status == "unknown" else "原附件已变更、删除或暂不可读。"
                )
            return await self._reply_local(bot, incoming, task.key, allowed, notice)

    async def _reply_local(
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        still_allowed: Callable[[], Awaitable[bool]],
        notice: str,
    ) -> tuple[str, ...] | None:
        outbound = TelegramTextOutbound(bot)
        try:
            sent = await outbound.send_guarded_private_text(
                OutboundText(incoming.chat, notice), before_attempt=still_allowed
            )
        except TelegramOutboundAuthorizationError:
            self._history.clear_scope(key.bot_id, key.actor.user)
            return None
        return (sent,)

    async def _deliver_result(  # noqa: PLR0913 - guarded turn delivery
        self,
        bot: Bot,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        result: TelegramTextTurnResult,
        still_allowed: Callable[[], Awaitable[bool]],
        *,
        remember: bool = True,
        send_artifact: Callable[[OutItem], Awaitable[NativeArtifactReceipt]]
        | None = None,
        send_sticker: Callable[[OutItem], Awaitable[NativeArtifactReceipt]]
        | None = None,
    ) -> tuple[str, ...] | None:
        outbound = TelegramTextOutbound(bot)
        if result.text:
            return await self._deliver_agent_text(
                outbound,
                incoming,
                key,
                result.text,
                still_allowed,
                remember=remember,
                send_artifact=send_artifact,
                send_sticker=send_sticker,
            )
        try:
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

    async def _deliver_agent_text(  # noqa: PLR0913 - platform receipt and scoped history
        self,
        outbound: TelegramTextOutbound,
        incoming: IncomingMessage,
        key: TelegramTextHistoryKey,
        text: str,
        still_allowed: Callable[[], Awaitable[bool]],
        *,
        remember: bool,
        send_artifact: Callable[[OutItem], Awaitable[NativeArtifactReceipt]]
        | None = None,
        send_sticker: Callable[[OutItem], Awaitable[NativeArtifactReceipt]]
        | None = None,
    ) -> tuple[str, ...] | None:
        from .private_delivery import TextDeliveryReceipt, deliver

        ids: list[str] = []
        revoked = False

        async def send_text(source: str) -> TextDeliveryReceipt:
            nonlocal revoked
            try:
                sent = await outbound.send_private_markdown(
                    OutboundText(incoming.chat, source), before_attempt=still_allowed
                )
            except TelegramOutboundAuthorizationError:
                revoked = True
                self._history.clear_scope(key.bot_id, key.actor.user)
                return TextDeliveryReceipt()
            ids.extend(sent)
            return TextDeliveryReceipt(
                delivered=(source,) if sent else (), complete=bool(sent)
            )

        async def record_artifact(item: OutItem) -> NativeArtifactReceipt:
            assert send_artifact is not None
            receipt = await send_artifact(item)
            if receipt.status == "confirmed" and receipt.message_id:
                ids.append(receipt.message_id)
            return receipt

        async def record_sticker(item: OutItem) -> NativeArtifactReceipt:
            assert send_sticker is not None
            receipt = await send_sticker(item)
            if receipt.status == "confirmed" and receipt.message_id:
                ids.append(receipt.message_id)
            return receipt

        delivery = await deliver(
            key.actor.storage_user_id,
            text,
            send_text=send_text,
            send_artifact=record_artifact if send_artifact is not None else None,
            send_sticker=record_sticker if send_sticker is not None else None,
        )
        if revoked or delivery.authorization_lost:
            self._history.clear_scope(key.bot_id, key.actor.user)
            return None
        if remember and delivery.delivered and not delivery.delivery_unknown:
            self._history.record_delivered(key, incoming.text, delivery.text)
        return tuple(ids) or None


def build_telegram_private_text_pilot(  # noqa: PLR0913 - explicit optional pilot dependencies
    *,
    settings: Callable[[], TelegramPrivatePilotSettings],
    session: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    guest_allowed: Callable[[TelegramPrivateAgentIdentity], Awaitable[bool]]
    | None = None,
    complete: TelegramCompletion | None,
    tools: Iterable[PrivateTool],
    profile_root: Path | None = None,
    agenda_root: Path | None = None,
    memory_root: Path | None = None,
    reminders_root: Callable[[], Path | None] = lambda: None,
    tasks_root: Callable[[], Path | None] = lambda: None,
    web_daily: Callable[[], int] = lambda: 0,
) -> TelegramPrivateTextPilot:
    """Compose the explicit pilot with fresh settings and a short-lived read session.

    The caller supplies exact enrollment or a guest policy and the completion.
    This function doesn't register a matcher or enable the pilot. An optional
    trusted profile root supplies only scoped private profile preferences. A separate
    agenda root enables local agenda reads. An optional memory root enables an
    explicit private note through the shared memory service, without a model.
    A runtime caller can build each settings snapshot with
    TelegramPrivatePilotSettings.from_enrollment; no WebUI guest credential
    or QQ state is used to authorize a Telegram actor.
    """

    async def authorize_in_session(
        bot: Bot, event: PrivateMessageEvent, db: AsyncSession
    ) -> TelegramPrivateAgentIdentity | None:
        snapshot = settings()
        if not snapshot.active:
            return None
        actor = await authorize_telegram_private_pilot(
            bot, event, db, settings=snapshot, guest_allowed=guest_allowed
        )
        return actor if snapshot == settings() else None

    async def authorize(
        bot: Bot, event: PrivateMessageEvent
    ) -> TelegramPrivateAgentIdentity | None:
        if not settings().active:
            return None
        try:
            async with session() as db:
                return await authorize_in_session(bot, event, db)
        except SQLAlchemyError:
            return None

    def enrolled(key: TelegramTextHistoryKey, *, sandbox: bool = False) -> bool:
        snapshot = settings()
        return (
            snapshot.active
            and (not sandbox or snapshot.sandbox_tools_enabled)
            and snapshot.enrollment is not None
            and snapshot.permits_mapping(
                str(key.bot_id), key.actor.user.platform_id, key.actor
            )
        )

    return TelegramPrivateTextPilot(
        authorize=authorize,
        authorize_in_session=authorize_in_session,
        complete=complete,
        tools=tools,
        session=session,
        media_enabled=lambda: settings().media_enabled,
        documents_enabled=lambda: settings().documents_enabled,
        vision_enabled=lambda: settings().vision_enabled,
        outbound_enabled=lambda: settings().outbound_enabled,
        auto_sticker_enabled=lambda: settings().auto_sticker_enabled,
        sandbox_inbox_enabled=lambda: settings().sandbox_inbox_enabled,
        enrolled=enrolled,
        sandbox_tools_enabled=lambda key: enrolled(key, sandbox=True),
        sandbox_execution_enabled=lambda _key: settings().sandbox_execution_enabled,
        sticker_intake_enabled=lambda: (
            (snapshot := settings()).enrollment is not None
            and snapshot.sticker_intake_enabled
        ),
        profile_root=profile_root,
        agenda_root=agenda_root,
        memory_root=memory_root,
        reminders_root=reminders_root,
        tasks_root=tasks_root,
        web_daily=web_daily,
    )
