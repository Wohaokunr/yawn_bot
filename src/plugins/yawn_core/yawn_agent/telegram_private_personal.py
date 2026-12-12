"""Bind the QQ private Agent's personal leaf tools to the current Telegram actor."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core import affinity_store
from src.plugins.yawn_core.checkin_service import CHECKIN_TIMEZONE, MAX_BATCH_GROUPS
from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.yawn_telegram_adapter import Adapter

from . import private_memory
from .private_context import SharedGroup
from .private_tools import (
    PrivateTool,
    PrivateToolContext,
    ScopedPrivateLeaf,
    _checkin,
    _checkin_status,
    _commands,
)
from .telegram_group_capture import group_agent_identity_admission
from .telegram_private_affinity import read_explicit, requested_view, select_room
from .telegram_private_agenda import (
    explicit_telegram_todo_args,
    run_scoped_todo,
    todo_receipt_requested,
)
from .telegram_private_countdowns import explicit_countdown_args, run_scoped_countdown
from .telegram_private_mood import explicit_mood_args, run_scoped_mood
from .telegram_private_notes import (
    explicit_notes_args,
    notebook_directory_requested,
    run_scoped_notes,
)
from .telegram_private_profile import (
    explicit_telegram_chat_pref_change,
    full_pref_receipt_requested,
    literal_pref_read,
    scoped_pref_change_result,
    telegram_chat_prefs_view,
)
from .telegram_private_views import READ_VIEWS, available_views, permits_view, read_view
from .tool_args import ERROR_INVALID_ARGS, ERROR_PERMISSION, ERROR_UPSTREAM, ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from contextlib import AbstractAsyncContextManager
    from datetime import datetime
    from pathlib import Path

    from nonebot.adapters.telegram import Bot
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .private_web_scope import ScopedPrivateWeb
    from .telegram_private_history import TelegramTextHistoryKey

# Do not send local /我的记忆 to a model. Facts explicitly shared with the Agent
# use the same core service with a separate scope and are never auto-recalled.
_FACT_TYPES = {
    "称呼": "preferred_address",
    "昵称": "display_name",
    "爱好": "hobby",
    "喜好": "preference",
    "讨厌的事": "dislike",
    "特长": "skill",
    "近况": "current_status",
}
_CATEGORIES = "|".join(_FACT_TYPES)
_SAVE = re.compile(rf"(?:请)?(?:帮我)?记住我的({_CATEGORIES})[：:]\s*(.+)")
_FORGET = re.compile(rf"(?:请)?忘记我的({_CATEGORIES}|全部私聊资料)[。！!]?")
_READ = re.compile(rf"(?:请)?(?:查看|回忆)你记住的我的({_CATEGORIES}|私聊资料)[。？?]?")
_QUERY = re.compile(r"(?:请)?回忆我的私聊资料[：:]\s*([^\r\n]{1,40})")
_ORGANIZER_TOOLS = {
    "todos": (explicit_telegram_todo_args, run_scoped_todo),
    "mood": (explicit_mood_args, run_scoped_mood),
    "notes": (partial(explicit_notes_args, private_owner=True), run_scoped_notes),
    "countdowns": (explicit_countdown_args, run_scoped_countdown),
}
_PREFS_READ = re.compile(r"查看我的(?:聊天|私聊)偏好[。？?]?")
_CHECK_IN = re.compile(r"(?:请)?(?:帮我|替我|给我)?(?:在这个群|在绑定群)?签到[。！!]?")

_BATCH_CHECK_IN = re.compile(
    r"群=(-[1-9][0-9]{0,15}(?:,-[1-9][0-9]{0,15}){1,4})"
    r"(?:\s+|[：:])(查询我的签到|帮我签到)"
)


def personal_fact_request(text: str) -> bool:
    text = text.strip()
    return any(pattern.fullmatch(text) for pattern in (_SAVE, _READ, _FORGET, _QUERY))


def personal_fact_scope(bot_id: int) -> str:
    return f"ta{bot_id:014x}"


def _denied() -> ToolError:
    return ToolError("这项操作没有当前私聊或绑定群的授权。", code=ERROR_PERMISSION)


def group_target_for(bot: Bot) -> int | None:
    # Half-initialized adapters and unit-test transports have no verified grant.
    if isinstance(bot.adapter, Adapter):
        return bot.adapter.current_group_agent_target(bot)
    return None


def group_choices_for(bot: Bot) -> tuple[int, ...]:
    if isinstance(bot.adapter, Adapter):
        return bot.adapter.current_group_agent_targets(bot)
    return ()


async def authorized_telegram_checkin_group(
    db: AsyncSession, key: TelegramTextHistoryKey, native: int,
) -> SharedGroup:
    """Resolve the same Bot's bound group through existing consent and features."""
    chat = ChatIdentity(Platform.TELEGRAM, IdentityKind.GROUP, str(native))
    granted = await group_agent_identity_admission(
        db, CommandActor(key.actor.user, chat), bot_id=key.bot_id,
    )
    if granted is None or granted[0] != key.actor.storage_user_id:
        raise _denied()
    if not await check_feature_permission(
        granted[0], None, "checkin", db
    ) or not await check_feature_permission(granted[0], granted[1], "checkin", db):
        raise _denied()
    row = await db.get(BotGroup, granted[1])
    if row is None:
        raise _denied()
    return SharedGroup(
        granted[1], row.group_name or f"群 {native}", agent_readable=False,
    )


@dataclass(slots=True)
class PersonalTools:
    key: TelegramTextHistoryKey
    incoming: IncomingMessage
    session: Callable[[], AbstractAsyncContextManager[AsyncSession]]
    current_actor: Callable[[AsyncSession], Awaitable[bool]]
    group_target: Callable[[], int | None]
    profile_root: Path | None = None
    memory_enabled: bool = False
    agenda_root: Path | None = None
    reminders_root: Callable[[], Path | None] = lambda: None
    enrolled: Callable[[], bool] = lambda: False
    organizer_original: bool = False
    tasks_root: Callable[[], Path | None] = lambda: None
    retained_turns: Callable[[], int] | None = None
    web_scope: ScopedPrivateWeb | None = None
    may_execute: Callable[[], Awaitable[bool]] | None = None
    group_choices: Callable[[], tuple[int, ...]] = lambda: ()
    bound_target: int | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.bound_target = self.current_target()

    def candidates(self) -> tuple[int, ...]:
        selected, _ = select_room(self.text)
        available = self.group_choices()
        if not available and (only := self.group_target()) is not None:
            available = (only,)
        if selected is not None:
            return (selected,) if selected in available else ()
        return available

    def current_target(self) -> int | None:
        room, _ = select_room(self.text)
        if room is not None:
            valid = self.organizer_original and room in self.candidates()
            return room if valid else None
        return None if self.text.startswith("群=") else self.group_target()

    async def visible_groups(self, db: AsyncSession) -> list[dict[str, str]]:
        async def authorized() -> list[dict[str, str]]:
            rows = []
            for room in self.candidates():
                try:
                    group = await authorized_telegram_checkin_group(db, self.key, room)
                except ToolError:
                    continue
                rows.append({"name": group.name, "selector": f"群={room}"})
            return rows

        candidates = await authorized()
        db.expire_all()
        if not candidates or candidates != await authorized():
            raise _denied()
        return candidates

    def same_inbox(self) -> bool:
        return (
            self.incoming.scope == "private"
            and not self.incoming.forwarded
            and self.incoming.sender == self.key.actor.user
            and self.incoming.chat == self.key.actor.user
        )

    @property
    def text(self) -> str:
        return self.incoming.text.strip()

    def _organizer_root(self, name: str) -> Path | None:
        return self.agenda_root if name == "todos" else self.profile_root

    def organizer_args(self, name: str) -> dict[str, Any] | None:
        if (
            self._organizer_root(name) is None
            or not self.organizer_original
            or not self.enrolled()
        ):
            return None
        read_args, _run_tool = _ORGANIZER_TOOLS[name]
        return read_args(self.text)

    def chat_pref_update(self) -> dict[str, Any] | None:
        if self.organizer_original and self.enrolled():
            return explicit_telegram_chat_pref_change(self.text)
        return None

    def checkin_batch(self) -> tuple[tuple[int, ...], bool] | None:
        """Do not infer an all-groups write from an omitted selector."""
        match = _BATCH_CHECK_IN.fullmatch(self.text)
        if not match or not self.organizer_original or not self.enrolled():
            return None
        rooms = tuple(map(int, match[1].split(",")))
        if (
            len(rooms) > MAX_BATCH_GROUPS or len(set(rooms)) != len(rooms)
            or not set(rooms) <= set(self.group_choices())
        ):
            return None
        return rooms, match[2] == "帮我签到"

    async def selected_checkin_groups(
        self, db: AsyncSession, *, write: bool,
    ) -> list[SharedGroup]:
        if not (batch := self.checkin_batch()):
            if write and not _CHECK_IN.fullmatch(select_room(self.text)[1]):
                raise _denied()
            return [await self.group(db)]
        if write != batch[1]:
            raise _denied()
        groups = [
            await authorized_telegram_checkin_group(db, self.key, room)
            for room in batch[0]
        ]
        if (
            self.checkin_batch() != batch
            or len({group.group_id for group in groups}) != len(groups)
        ):
            raise _denied()
        return groups

    def projection(self, tools: Iterable[PrivateTool]) -> tuple[ScopedPrivateLeaf, ...]:  # noqa: C901, PLR0912 - one allowlist projection
        if not self.same_inbox():
            return ()
        definitions = {tool.name: tool for tool in tools}
        view: dict[str, PrivateTool] = {}

        def include(name: str, description: str, **properties: Any) -> None:
            if tool := definitions.get(name):
                fields = {
                    key: {**tool.properties[key], **({"enum": val} if val else {})}
                    for key, val in properties.items()
                }
                view[name] = replace(
                    tool,
                    description=description,
                    properties=fields,
                    required=tuple(k for k in tool.required if k in fields),
                    writes=tool.writes
                    and (name != "chat_prefs" or properties.get("action") == ["set"])
                    and (name != "todos" or properties.get("action") not in (
                        ["list"], ["clear_done"],
                    ))
                    and name != "affinity"
                    and name not in READ_VIEWS,
                )

        include(
            "list_commands",
            "查本人在 Telegram 私聊可用的命令，可按关键词筛选。",
            query=None,
            scene=["private"],
        )
        for name, description, actions in available_views(self):
            include(name, description, **({"action": actions} if actions else {}))
        if batch := self.checkin_batch():
            if batch[1]:
                include("checkin", "仅替本人在原文点名的全部绑定群签到。")
            else:
                include("my_status", "查询本人点名各群的签到。", view=["checkin"])
        elif self.bound_target is not None:
            include(
                "my_status", "查本人在此 Bot 绑定群的签到记录和积分。", view=["checkin"]
            )
            if _CHECK_IN.fullmatch(select_room(self.text)[1]):
                include("checkin", "替本人在此 Bot 已获准的绑定群签到。")
        if requested := requested_view(self):
            name, view_name = requested
            field = "action" if name == "affinity" else "view"
            include(
                name, "只读本人这条消息指定的好感或签到项目，不结算、不代购。",
                **{field: [view_name]},
            )
        if self.profile_root is not None:
            if (change := self.chat_pref_update()) is not None:
                include(
                    "chat_prefs", "仅保存本人这条消息明确指定的偏好，不能改值。",
                    action=["set"], **{key: [value] for key, value in change.items()},
                )
            else:
                include(
                    "chat_prefs",
                    "查看本人在这个 Bot 的私聊偏好，不修改设置。",
                    action=["get"],
                )
        for name in _ORGANIZER_TOOLS:
            if (tool := definitions.get(name)) and (
                request := self.organizer_args(name)
            ):
                include(
                    name,
                    (
                        "只按本人明确给出的待办动作、编号和参数操作；清理只生成确认预览。"
                        if name == "todos" else tool.description
                    ),
                    **{
                        key: (
                            None if key in {"note", "content", "keyword", "title"}
                            else [value]
                        )
                        for key, value in request.items()
                    },
                )
        if self.memory_enabled:
            if match := _SAVE.fullmatch(self.text):
                include(
                    "remember_about_me",
                    "只保存本人本轮明确给出的原文和类别，不分享给群。",
                    key=[_FACT_TYPES[match[1]]],
                    content=None,
                )
            if match := _FORGET.fullmatch(self.text):
                args = (
                    {"key": [_FACT_TYPES[match[1]]]} if match[1] in _FACT_TYPES else {}
                )
                include(
                    "forget_about_me",
                    "删除本人明确要求从本 Bot 私聊 Agent 忘掉的资料。",
                    **args,
                )
            if query := _QUERY.fullmatch(self.text):
                include(
                    "recall",
                    "仅搜索本人的 Agent 资料和逐条授权的本人原文，不读本地命令记忆。",
                    query=[query[1].strip()], where=["private_chat"],
                )
            if _READ.fullmatch(self.text):
                include(
                    "recall",
                    "只查明确让本 Bot 记住的本人资料，不读群或旧私聊。",
                )
        return tuple(
            ScopedPrivateLeaf(tool, partial(self.execute, name))
            for name, tool in view.items()
        )

    async def group(self, db: AsyncSession) -> SharedGroup:
        native = self.current_target()
        if native is None or native != self.bound_target:
            raise _denied()
        group = await authorized_telegram_checkin_group(db, self.key, native)
        if self.current_target() != native:
            raise _denied()
        return group


    async def execute(
        self, name: str, args: dict[str, Any], ctx: PrivateToolContext
    ) -> dict[str, Any]:
        if (
            not self.same_inbox()
            or ctx.user_id != self.key.actor.storage_user_id
            or ctx.bot_id != self.key.bot_id
        ):
            raise _denied()
        try:
            async with self.session() as db:
                if not await self.current_actor(db):
                    raise _denied()
                result = await self.dispatch(db, name, args, ctx)
                if not await self.current_actor(db) or (
                    name in READ_VIEWS and not permits_view(self, name)
                ):
                    raise _denied()
                return result
        except SQLAlchemyError as exc:
            raise ToolError("本人数据暂时不可用。", code=ERROR_UPSTREAM) from exc

    async def dispatch(  # noqa: PLR0911 - each original service has its own grant
        self, db: AsyncSession, name: str, args: dict[str, Any], ctx: PrivateToolContext
    ) -> dict[str, Any]:
        scoped = replace(ctx, session=db)
        if name in READ_VIEWS:
            return await read_view(self, db, name, args, ctx.now)
        if name in _ORGANIZER_TOOLS or name == "chat_prefs":
            return await self.organizer(name, args, ctx)
        if name == "list_commands":
            return await _commands(scoped, args, platform=Platform.TELEGRAM)
        if name == "affinity" or (
            name == "my_status" and args.get("view", "checkin") != "checkin"
        ):
            return await read_explicit(self, scoped, name, args)
        if name in {"my_status", "checkin"}:
            write = name == "checkin"
            selected = await self.selected_checkin_groups(db, write=write)
            scoped.groups = selected
            if not write:
                status = await _checkin_status(scoped, None)
                db.expire_all()
                if await self.selected_checkin_groups(db, write=False) != selected:
                    raise _denied()
                return status
            with affinity_store.user_files(scoped.user_id, self.key.actor.user):
                result = await _checkin(scoped, None)
            await db.flush()
            db.expire_all()
            if (
                not await self.current_actor(db)
                or await self.selected_checkin_groups(db, write=True) != selected
                or len(result["results"]) != len(selected)
            ):
                raise _denied()
            await db.commit()
            ctx.mutated = scoped.mutated
            return result
        if not self.memory_enabled:
            raise _denied()
        return await self.facts(db, name, args, ctx.now)

    async def organizer(
        self, name: str, args: dict[str, Any], ctx: PrivateToolContext
    ) -> dict[str, Any]:
        if (root := self._organizer_root(name)) is None:
            raise _denied()
        if name == "chat_prefs":
            return await self.chat_prefs(args, ctx)
        request = self.organizer_args(name)
        if request is None or args != request:
            raise _denied()
        _read_args, run_tool = _ORGANIZER_TOOLS[name]
        if name == "notes" and notebook_directory_requested(self.text):
            run_tool = partial(run_scoped_notes, include_directory=True)
        elif name == "todos" and todo_receipt_requested(self.text):
            run_tool = partial(run_scoped_todo, full_receipt=True)
        result = await asyncio.to_thread(
            run_tool,
            root,
            self.key,
            request,
            ctx.now,
            int(self.incoming.message_id),
        )
        if args["action"] not in {"history", "list", "search", "clear_done"}:
            ctx.mutated = True
        return result

    async def chat_prefs(
        self, args: dict[str, Any], ctx: PrivateToolContext,
    ) -> dict[str, Any]:
        if self.profile_root is None:
            raise _denied()
        if args == {"action": "get"}:
            full = (
                self.organizer_original and self.enrolled()
                and (_PREFS_READ.fullmatch(self.text) is not None
                     or literal_pref_read(self.text))
            )
            return await asyncio.to_thread(
                telegram_chat_prefs_view, self.profile_root, self.key, full=full,
            )
        change = self.chat_pref_update()
        if change is None or args != {"action": "set", **change}:
            raise _denied()
        result = await asyncio.to_thread(
            scoped_pref_change_result, self.profile_root, self.key,
            args=change, message_id=int(self.incoming.message_id),
            full=full_pref_receipt_requested(self.text),
        )
        ctx.mutated = True
        return result


    async def facts(  # noqa: C901 - literal personal memory actions
        self, db: AsyncSession, name: str, args: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        if now.tzinfo is not None:
            now = now.astimezone(CHECKIN_TIMEZONE).replace(tzinfo=None)
        user = self.key.actor.storage_user_id
        scope = personal_fact_scope(self.key.bot_id)
        if name == "recall" and (query := _QUERY.fullmatch(self.text)):
            from .telegram_private_memory_lifecycle import recall_authorized

            if not self.enrolled() or not self.organizer_original or args != {
                "query": query[1].strip(), "where": "private_chat"
            }:
                raise _denied()
            return await recall_authorized(db, self.key, args["query"], now)
        if name == "recall" and (read := _READ.fullmatch(self.text)):
            wanted = _FACT_TYPES.get(read[1])
            rows = await private_memory.list_facts(
                db, user, now=now, memory_scope=scope
            )
            return {
                "remembered": [
                    private_memory.fact_view(row)
                    for row in rows
                    if wanted is None or row.memory_key == wanted
                ]
            }
        if name == "remember_about_me" and (save := _SAVE.fullmatch(self.text)):
            if (
                args.get("key") != _FACT_TYPES[save[1]]
                or args.get("content") != save[2]
            ):
                raise ToolError(
                    "只保存本人明确给出的原文和类别。", code=ERROR_INVALID_ARGS
                )
            try:
                with affinity_store.user_files(user, self.key.actor.user):
                    saved = await private_memory.remember(
                        db,
                        user,
                        args["key"],
                        args["content"],
                        now=now,
                        memory_scope=scope,
                    )
            except ValueError as exc:
                raise ToolError(str(exc), code=ERROR_INVALID_ARGS) from exc
            result = {"saved": not saved.get("kept", False), "key": saved["key"]}
        elif name == "forget_about_me" and (forget := _FORGET.fullmatch(self.text)):
            wanted = _FACT_TYPES.get(forget[1])
            if args.get("key") != wanted:
                raise _denied()
            result = await private_memory.forget(
                db, user, key=wanted, now=now, memory_scope=scope
            )
        else:
            raise _denied()
        if not await self.current_actor(db):
            raise _denied()
        await db.commit()
        return result
