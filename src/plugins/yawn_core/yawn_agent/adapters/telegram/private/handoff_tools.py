"""Bind the confirmed handoff's literal action to original QQ private tools."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.yawn_agent.private.tools import (
    TOOLS_BY_NAME,
    ScopedPrivateLeaf,
)
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_NOT_FOUND,
    ERROR_PERMISSION,
    ToolError,
)

from .agenda import (
    add_telegram_private_todo,
    explicit_telegram_todo_title,
    telegram_pending_todos_for_worker,
)
from .notes import explicit_notes_args, run_scoped_notes
from .pilot_bootstrap import (
    telegram_private_agenda_root,
    telegram_private_profile_root,
)
from .reminders import reminder_root
from .views import scoped_reminder_titles

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from datetime import datetime
    from pathlib import Path

    from src.plugins.yawn_core.yawn_agent.private.tools import PrivateToolContext

    from .history import TelegramTextHistoryKey

_TODO_LIST = re.compile(r"(?:请|帮我)?(?:查|查看|列出)我的(?:私聊)?(?:待办|待办清单)")
_REMINDER_LIST = re.compile(r"(?:请|帮我)?(?:查|查看|列出)我的(?:私聊)?提醒(?:列表)?")


@dataclass(slots=True)
class ConfirmedHandoffTool:
    leaf: ScopedPrivateLeaf
    verified: bool = False
    write_receipt: str | None = None


@dataclass(frozen=True, slots=True)
class _Action:
    name: str
    args: dict[str, Any]
    root_for: Callable[[Mapping[str, str]], Path | None]


def _action(text: str) -> _Action | None:
    if title := explicit_telegram_todo_title(text):
        return _Action("todos", {"action": "add", "content": title},
                       telegram_private_agenda_root)
    if _TODO_LIST.fullmatch(text):
        return _Action("todos", {"action": "list"}, telegram_private_agenda_root)
    if _REMINDER_LIST.fullmatch(text):
        return _Action("reminders", {"action": "list"}, reminder_root)
    if (notes := explicit_notes_args(text)) and notes["action"] in {
        "list", "search", "add",
    }:
        return _Action("notes", notes, telegram_private_profile_root)
    return None


def _read_or_append(
    action: _Action, root: Path, key: TelegramTextHistoryKey,
    now: datetime, source: tuple[int, int],
) -> dict[str, Any]:
    group_id, message_id = source
    if action.name == "notes":
        return run_scoped_notes(
            root, key, action.args, now, message_id,
            source_chat_id=group_id if action.args["action"] == "add" else None,
        )
    if action.name == "reminders":
        return scoped_reminder_titles(root, key)
    if action.args["action"] == "add":
        item_id = add_telegram_private_todo(
            root, key, now, action.args, source_message_id=message_id,
            source_chat_id=group_id,
        )
        return {"saved": item_id}
    if (data := telegram_pending_todos_for_worker(root, key, now)) is not None:
        return data
    raise ToolError("本人私聊待办暂不可读取。", code=ERROR_NOT_FOUND)


def is_handoff_tool_request(text: str) -> bool:
    return _action(text.strip()) is not None


def confirmed_handoff_tool(
    key: TelegramTextHistoryKey,
    text: str,
    source: tuple[int, int],
    current: Callable[[], Awaitable[bool]],
) -> ConfirmedHandoffTool | None:
    """Never let an Agent reinterpret the approved operation or widen its inputs."""
    action = _action(text.strip())
    if action is None or (root := action.root_for(os.environ)) is None:
        return None
    name, expected = action.name, action.args
    original = TOOLS_BY_NAME[name]
    writes = expected["action"] == "add"

    async def run(args: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:
        if (
            args != expected or ctx.user_id != key.actor.storage_user_id
            or ctx.bot_id != key.bot_id or not await current()
            or action.root_for(os.environ) != root
        ):
            raise ToolError("未授权执行这项私聊操作。", code=ERROR_PERMISSION)
        result = await asyncio.to_thread(
            _read_or_append, action, root, key, ctx.now, source
        )
        if not await current():
            raise ToolError("私聊授权已变更。", code=ERROR_PERMISSION)
        bound.verified = True
        if writes:
            bound.write_receipt = (
                "已添加到你的私聊待办。" if name == "todos"
                else "已保存到你的私聊笔记。"
            )
        return result

    leaf = replace(
        original, description="执行且仅执行本人已经确认的这项私聊操作。",
        properties={
            arg: {**original.properties[arg], "enum": [value]}
            for arg, value in expected.items()
        },
        required=tuple(expected), writes=writes,
    )
    bound = ConfirmedHandoffTool(ScopedPrivateLeaf(leaf, run))
    return bound
