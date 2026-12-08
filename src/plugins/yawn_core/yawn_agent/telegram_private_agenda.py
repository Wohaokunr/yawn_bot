"""Manage scoped agenda records without scheduling or dispatching."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from .private_organizer import todos_for_record
from .telegram_private_profile import (
    TelegramPrivateRecord,
    provision_telegram_private_record,
    read_telegram_private_record,
    update_telegram_agenda_record,
)
from .tool_args import (
    ERROR_DUPLICATE,
    ERROR_INVALID_ARGS,
    ERROR_QUOTA,
    ERROR_UPSTREAM,
    ToolError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
    from typing import Any

    from .telegram_private_history import TelegramTextHistoryKey

_UTC_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MAX_ITEMS = 32
_MAX_TITLE = 160
_MAX_ITEM_ID = 2**31 - 1
_MAX_ID_DIGITS = len(str(_MAX_ITEM_ID))
_BEIJING = ZoneInfo("Asia/Shanghai")
TASK_COMMAND = "/待办"
_TASK_HELP = "用 /待办 查看，/待办 添加 内容 、/待办 完成 编号或 /待办 恢复 编号。"
_EXPLICIT_ADD = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:添加|新增)\s*(?:一条|一项)?\s*待办(?:事项)?"
    r"(?:\s*[:：]\s*| +)(?P<title>.+)"
)

_EXPLICIT_LIST = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:查看|列出|看看)\s*(?:我的)?\s*待办(?:事项)?"
)
_EXPLICIT_STATUS = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?P<action>完成|恢复)\s*"
    r"(?:待办(?:事项)?\s*)?(?:#\s*|第\s*)?(?P<id>[0-9]{1,10})(?:\s*号)?"
)


def telegram_todo_command(text: str) -> str | None:
    """Map explicit owner text to the existing private command, not the model."""
    text = text.strip()
    if _EXPLICIT_LIST.fullmatch(text):
        return TASK_COMMAND
    match = _EXPLICIT_STATUS.fullmatch(text)
    if match and ("待办" in text or "#" in text):
        return f"{TASK_COMMAND} {match['action']} {match['id']}"
    return None


@dataclass(frozen=True, slots=True, repr=False)
class TelegramAgendaItem:
    item_id: int
    kind: Literal["task", "reminder"]
    title: str
    due_at: datetime | None
    done: bool


def _parse_item(raw: object) -> TelegramAgendaItem | None:
    if not isinstance(raw, dict):
        return None
    item_id, kind, title, due, done = (
        raw.get(key) for key in ("id", "kind", "title", "due_at", "done")
    )
    if (
        type(item_id) is not int
        or not 0 < item_id <= _MAX_ITEM_ID
        or kind not in ("task", "reminder")
        or type(title) is not str
        or not 0 < len(title) <= _MAX_TITLE
        or not title.isprintable()
        or not title.strip()
        or type(done) is not bool
    ):
        return None
    due_at = None
    if due is not None:
        if type(due) is not str or not _UTC_TIMESTAMP.fullmatch(due):
            return None
        try:
            due_at = datetime.fromisoformat(due[:-1] + "+00:00")
        except ValueError:
            return None
    elif kind == "reminder":
        return None
    return TelegramAgendaItem(item_id, kind, title, due_at, done)


def _parse_items(raw: object) -> tuple[TelegramAgendaItem, ...] | None:
    if not isinstance(raw, list) or len(raw) > _MAX_ITEMS:
        return None
    before: set[int] = set()
    items: list[TelegramAgendaItem] = []
    for row in raw:
        item = _parse_item(row)
        if item is None or item.item_id in before:
            return None
        before.add(item.item_id)
        items.append(item)
    return tuple(items)


def load_telegram_private_agenda(
    root: Path, scope: TelegramTextHistoryKey
) -> tuple[TelegramAgendaItem, ...] | None:
    """Read version 1 agenda items for a scope the caller already authorized.

    Missing and malformed records return None; an empty valid agenda returns ().
    Never scans identities, reads QQ or profile records, or schedules a send.
    """
    data = read_telegram_private_record(root, scope, TelegramPrivateRecord.AGENDA)
    if data is None:
        return None
    return _parse_items(data.get("items"))


def _agenda_row(item: TelegramAgendaItem) -> dict[str, object]:
    due = item.due_at
    due_at = None
    if due is not None:
        if due.utcoffset() is None or due.microsecond:
            msg = "agenda deadlines require a timezone and whole seconds"
            raise ValueError(msg)
        due_at = due.astimezone(timezone.utc).isoformat(timespec="seconds")
        due_at = due_at.removesuffix("+00:00") + "Z"
    return {
        "id": item.item_id,
        "kind": item.kind,
        "title": item.title,
        "due_at": due_at,
        "done": item.done,
    }


def provision_telegram_private_agenda(
    root: Path, scope: TelegramTextHistoryKey, items: tuple[TelegramAgendaItem, ...]
) -> bool:
    """Seed an explicitly authorized agenda once, never replacing an existing one.

    The caller must authorize the scope and supply the entire record. No
    message handler, scheduler, legacy store or production path calls this.
    """
    if len(items) > _MAX_ITEMS:
        return False
    try:
        rows = [_agenda_row(item) for item in items]
    except (TypeError, ValueError, OverflowError):
        return False
    if _parse_items(rows) is None:
        return False
    return provision_telegram_private_record(
        root, scope, TelegramPrivateRecord.AGENDA, {"items": rows}
    )


def format_telegram_private_agenda(root: Path, scope: TelegramTextHistoryKey) -> str:
    """Return a bounded unformatted reply for the same authorized private chat."""
    items = load_telegram_private_agenda(root, scope)
    if items is None:
        return "暂时无法读取你的 Telegram 日程。"
    return _format_agenda_items(items)


def _format_agenda_items(items: tuple[TelegramAgendaItem, ...]) -> str:
    pending = [item for item in items if not item.done]
    if not pending:
        return "你没有待办任务或提醒。"
    limit = 8
    lines = ["你的 Telegram 待办与提醒："]
    for item in pending[:limit]:
        label = "提醒" if item.kind == "reminder" else "任务"
        due = f"（{item.due_at:%Y-%m-%d %H:%M} UTC）" if item.due_at else ""
        marker = f" #{item.item_id}" if item.kind == "task" else ""
        lines.append(f"• {label}{marker}：{item.title}{due}")
    if len(pending) > limit:
        lines.append(f"还有 {len(pending) - limit} 项未显示。")
    return "\n".join(lines)


def _todo_record(items: tuple[TelegramAgendaItem, ...]) -> dict[str, Any]:
    return {
        "next_id": max((item.item_id for item in items), default=0) + 1,
        "todos": [
            {"id": item.item_id, "content": item.title, "done": item.done}
            for item in items
            if item.kind == "task"
        ],
    }


def _parse_task_action(text: str) -> dict[str, Any] | None:
    words = text.split(maxsplit=2)
    if len(words) != 3:  # noqa: PLR2004 - command, action and argument
        return None
    _, action, arg = words
    if action == "添加" and arg.isprintable():
        return {"action": "add", "content": arg}
    if (
        action in {"完成", "恢复"}
        and arg.isascii()
        and arg.isdecimal()
        and len(arg) <= _MAX_ID_DIGITS
        and 0 < int(arg) <= _MAX_ITEM_ID
    ):
        return {"action": "done" if action == "完成" else "undo", "id": int(arg)}
    return None


def explicit_telegram_todo_title(text: str) -> str | None:
    """Recognize only a direct, single-line request and bind its literal title."""
    match = _EXPLICIT_ADD.fullmatch(text.strip())
    title = match["title"].strip() if match is not None else ""
    return title if title and title.isprintable() else None


def _apply_telegram_task_change(
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    args: dict[str, Any],
    *,
    source_message_id: int | None = None,
) -> tuple[int, str]:
    local_now = now.astimezone(_BEIJING)
    changed: tuple[int, str] | None = None

    def change(record: dict[str, Any]) -> dict[str, Any]:
        nonlocal changed
        items = _parse_items(record.get("items"))
        if items is None:
            msg = "现有日程无法读取，未修改任何内容。"
            raise ToolError(msg, code=ERROR_INVALID_ARGS)
        shared = _todo_record(items)
        if args["action"] == "add":
            if source_message_id is not None and any(
                row.get("source_message_id") == source_message_id
                for row in record["items"]
            ):
                msg = "这条消息已经添加过待办。"
                raise ToolError(msg, code=ERROR_DUPLICATE)
            if len(items) >= _MAX_ITEMS or shared["next_id"] > _MAX_ITEM_ID:
                msg = "日程已满，不能再添加待办。"
                raise ToolError(msg, code=ERROR_QUOTA)
            added = todos_for_record(shared, args, local_now)["added"]
            task = TelegramAgendaItem(
                added["id"], "task", added["content"], None, done=False
            )
            changed = (task.item_id, task.title)
            row = _agenda_row(task)
            if source_message_id is not None:
                row["source_message_id"] = source_message_id
            return {**record, "items": [*record["items"], row]}
        todo = todos_for_record(shared, args, local_now)["todo"]
        if source_message_id is not None and any(
            row["id"] == todo["id"]
            and source_message_id <= row.get("last_task_status_message_id", 0)
            for row in record["items"]
        ):
            raise ToolError("这条待办操作已经处理或已过时。", code=ERROR_DUPLICATE)
        changed = (todo["id"], "")
        return {
            **record,
            "items": [
                {
                    **row,
                    "done": todo["done"],
                    **(
                        {"last_task_status_message_id": source_message_id}
                        if source_message_id is not None
                        else {}
                    ),
                }
                if row["id"] == todo["id"]
                else row
                for row in record["items"]
            ],
        }

    if not update_telegram_agenda_record(root, scope, change) or changed is None:
        msg = "暂时无法保存待办，请稍后再试。"
        raise ToolError(msg, code=ERROR_UPSTREAM)
    return changed


def add_telegram_private_todo(
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    args: Mapping[str, object],
    *,
    source_message_id: int | None = None,
) -> int:
    """Append through the original organizer and return only the committed ID.

    The caller supplies the trusted root and authorizes this exact private scope
    and this explicit add request. The tool supplies only an add and its text;
    the trusted native message ID prevents repeat writes of the same request.
    """
    content = args.get("content")
    if (
        args.keys() != {"action", "content"}
        or args["action"] != "add"
        or not isinstance(content, str)
        or not content
        or not content.isprintable()
    ):
        msg = "只支持添加一条待办，请提供待办内容。"
        raise ToolError(msg, code=ERROR_INVALID_ARGS)
    item_id, _ = _apply_telegram_task_change(
        root,
        scope,
        now,
        {"action": "add", "content": content},
        source_message_id=source_message_id,
    )
    return item_id


def update_telegram_tasks(
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    text: str,
    *,
    source_message_id: int | None = None,
) -> str:
    """Run explicit Telegram task commands through the same organizer as QQ."""
    if text == TASK_COMMAND:
        items = load_telegram_private_agenda(root, scope)
        if items is None:
            return "暂无可读取的日程。可以用 /待办 添加 内容 创建第一条待办。"
        record = _todo_record(items)
        result = todos_for_record(
            record, {"action": "list", "limit": _MAX_ITEMS}, now.astimezone(_BEIJING)
        )
        by_id = {item.item_id: item for item in items if item.kind == "task"}
        return _format_agenda_items(tuple(by_id[row["id"]] for row in result["todos"]))
    args = _parse_task_action(text)
    if args is None:
        return _TASK_HELP
    try:
        item_id, title = _apply_telegram_task_change(
            root,
            scope,
            now,
            args,
            source_message_id=source_message_id if args["action"] != "add" else None,
        )
    except ToolError as exc:
        return str(exc)
    if args["action"] == "add":
        return f"已添加待办 #{item_id}：{title}"
    verb = "完成" if args["action"] == "done" else "恢复"
    return f"已{verb}待办 #{item_id}。"
