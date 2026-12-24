# ruff: noqa: TID252
"""Manage scoped agenda records without scheduling or dispatching."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from src.plugins.yawn_core.yawn_agent.private.organizer import (
    PRIORITY_LABELS,
    fmt,
    todos_for_record,
)
from src.plugins.yawn_core.yawn_agent.private.store import LIMITS
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_DUPLICATE,
    ERROR_INVALID_ARGS,
    ERROR_QUOTA,
    ERROR_UPSTREAM,
    ToolError,
)

from ..organizer_args import literal_organizer_args, valid_organizer_text
from .profile import (
    LEGACY_AGENDA_REMINDER_LIMIT,
    TelegramPrivateRecord,
    provision_telegram_private_record,
    read_telegram_private_record,
    update_telegram_agenda_record,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
    from typing import Any

    from .history import TelegramTextHistoryKey

_UTC_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MAX_AGENDA_ROWS = LIMITS["todos"] + LEGACY_AGENDA_REMINDER_LIMIT
_MAX_TITLE = 160
_MAX_ITEM_ID = 2**31 - 1
_MAX_ID_DIGITS = len(str(_MAX_ITEM_ID))
_BEIJING = ZoneInfo("Asia/Shanghai")
TASK_COMMAND = "/待办"
_TASK_HELP = (
    "用 /待办 查看、/待办 添加 内容、/待办 完成 编号、"
    "/待办 恢复 编号或 /待办 删除 编号。"
    "限期任务：/待办 限期 2099-01-02 | 内容（北京时间，不会发送提醒）。"
    "优先级：/待办 重要 内容；也可用「普通」或「不急」。"
    "清理：/待办 清理已完成（先预览，再确认）。"
    "列表可指定条数，如 /待办 全部 最近12条（1 到 30 条）。"
)
_TASK_ACTIONS = {"完成": "done", "恢复": "undo", "删除": "delete"}
_PRIORITY = {label: key for key, label in PRIORITY_LABELS.items()}
_TASK_CLEAR = f"{TASK_COMMAND} 清理已完成"
_CONFIRM_CLEAR = re.compile(r"/待办 确认清理 ([0-9a-f]{16})")
_LIST_LIMIT = 8
_LIST_MAX = 30
_MAX_LIST_CHARS = 3800
_LIMITED_LIST = re.compile(
    r"(/待办(?: 查看| 全部| 已完成)?) 最近([1-9][0-9]?)条"
)
_TASK_LIST_COMMANDS = {
    TASK_COMMAND: "pending",
    f"{TASK_COMMAND} 查看": "pending",
    f"{TASK_COMMAND} 全部": "all",
    f"{TASK_COMMAND} 已完成": "completed",
}
_TASK_WITH_DEADLINE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\s*\|\s*(.+)", re.DOTALL)
_EXPLICIT_ADD = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:添加|新增)\s*(?:一条|一项)?\s*待办(?:事项)?"
    r"(?:\s*[:：]\s*| +)(?P<title>.+)"
)

_EXPLICIT_LIST = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:查看|列出|看看)\s*(?:我的)?\s*"
    r"(?P<view>全部|已完成)?\s*待办(?:事项)?"
)
_EXPLICIT_STATUS = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?P<action>完成|恢复|删除)\s*"
    r"(?:待办(?:事项)?\s*)?(?:#\s*|第\s*)?(?P<id>[0-9]{1,10})(?:\s*号)?"
)


def telegram_todo_command(text: str) -> str | None:
    """Map explicit owner text to the existing private command, not the model."""
    text = text.strip()
    if listing := _EXPLICIT_LIST.fullmatch(text):
        view = listing["view"]
        return f"{TASK_COMMAND} {view}" if view else TASK_COMMAND
    match = _EXPLICIT_STATUS.fullmatch(text)
    if match is None or ("待办" not in text and "#" not in text):
        return None
    if match["action"] == "删除" and "待办" not in text:
        return None
    return f"{TASK_COMMAND} {match['action']} {match['id']}"


@dataclass(frozen=True, slots=True, repr=False)
class TelegramAgendaItem:
    item_id: int
    kind: Literal["task", "reminder"]
    title: str
    due_at: datetime | None
    done: bool
    priority: str = "normal"
    done_at: str | None = None  # QQ organizer minute, in Beijing time


def _completion_stamp(value: object) -> str | None:
    if not isinstance(value, str) or len(value) != len("YYYY-MM-DD HH:MM"):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return value if fmt(when) == value else None


def _parse_item(raw: object) -> TelegramAgendaItem | None:
    if not isinstance(raw, dict):
        return None
    item_id, kind, title, due, done = (
        raw.get(key) for key in ("id", "kind", "title", "due_at", "done")
    )
    priority = raw.get("priority", "normal")
    if (
        type(item_id) is not int
        or not 0 < item_id <= _MAX_ITEM_ID
        or kind not in ("task", "reminder")
        or type(title) is not str
        or not 0 < len(title) <= _MAX_TITLE
        or not (valid_organizer_text(title) if kind == "task" else title.isprintable())
        or not title.strip()
        or type(done) is not bool
        or not isinstance(priority, str)
        or priority not in PRIORITY_LABELS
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
    # Old v1 tasks may have only the done flag. Do not invent a date for them.
    stamp = _completion_stamp(raw.get("done_at")) if done and kind == "task" else None
    return TelegramAgendaItem(item_id, kind, title, due_at, done, priority, stamp)


def _parse_items(raw: object) -> tuple[TelegramAgendaItem, ...] | None:
    if not isinstance(raw, list) or len(raw) > _MAX_AGENDA_ROWS:
        return None
    before: set[int] = set()
    items: list[TelegramAgendaItem] = []
    for row in raw:
        item = _parse_item(row)
        if item is None or item.item_id in before:
            return None
        before.add(item.item_id)
        items.append(item)
    reminders = sum(item.kind == "reminder" for item in items)
    if (
        reminders > LEGACY_AGENDA_REMINDER_LIMIT
        or len(items) - reminders > LIMITS["todos"]
    ):
        return None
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
        **({"priority": item.priority} if item.priority != "normal" else {}),
        **({"done_at": item.done_at} if item.done and item.kind == "task"
           and _completion_stamp(item.done_at) is not None else {}),
    }


def provision_telegram_private_agenda(
    root: Path, scope: TelegramTextHistoryKey, items: tuple[TelegramAgendaItem, ...]
) -> bool:
    """Seed an explicitly authorized agenda once, never replacing an existing one.

    The caller must authorize the scope and supply the entire record. No
    message handler, scheduler, legacy store or production path calls this.
    """
    if len(items) > _MAX_AGENDA_ROWS:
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


def _format_agenda_items(
    items: tuple[TelegramAgendaItem, ...], *,
    include_completed: bool = False, limit: int = _LIST_LIMIT,
) -> str:
    shown = [item for item in items if include_completed or not item.done]
    if not shown:
        if include_completed:
            return "未找到符合条件的待办。"
        return "你没有待办任务或提醒。"
    subject = "待办" if include_completed else "待办与提醒"
    lines = [f"你的 Telegram {subject}："]
    length = len(lines[0])
    for item in shown[:limit]:
        label = "提醒" if item.kind == "reminder" else "任务"
        due = format_telegram_deadline(item)
        marker = f" #{item.item_id}" if item.kind == "task" else ""
        state = "（已完成）" if item.done else ""
        if item.done_at:
            state += f"（完成于 {item.done_at} 北京时间）"
        priority = (
            f"【{PRIORITY_LABELS[item.priority]}】" if item.priority != "normal" else ""
        )
        line = f"• {label}{marker}：{priority}{item.title}{due}{state}"
        # Bound the native reply even for supplementary-plane titles.
        length += len(line.encode("utf-16-le")) // 2 + 1
        if length > _MAX_LIST_CHARS:
            break
        lines.append(line)
    if omitted := len(shown) - len(lines) + 1:
        lines.append(f"还有 {omitted} 项未显示。")
    return "\n".join(lines)


def _local_due(due: datetime) -> datetime:
    try:
        return due.astimezone(_BEIJING)
    except OverflowError:
        return due


def format_telegram_deadline(item: TelegramAgendaItem) -> str:
    if item.due_at is None:
        return ""
    if item.kind == "reminder":
        return f"（{item.due_at:%Y-%m-%d %H:%M} UTC）"
    local = _local_due(item.due_at)
    zone = "北京时间" if local.tzinfo is _BEIJING else "UTC"
    return f"（截止 {local:%Y-%m-%d %H:%M} {zone}）"



def _todo_record(items: tuple[TelegramAgendaItem, ...]) -> dict[str, Any]:
    return {
        "next_id": max((item.item_id for item in items), default=0) + 1,
        "todos": [
            {
                "id": item.item_id,
                "content": item.title,
                "done": item.done,
                "priority": item.priority,
                **({"done_at": item.done_at} if item.done_at else {}),
                "due": (
                    _local_due(item.due_at).date().isoformat()
                    if item.due_at is not None
                    else None
                ),
            }
            for item in items
            if item.kind == "task"
        ],
    }


def _parse_task_action(text: str) -> dict[str, Any] | None:
    words = text.split(maxsplit=2)
    if len(words) != 3:  # noqa: PLR2004 - command, action and argument
        return None
    _, action, arg = words
    if (
        action == "限期"
        and valid_organizer_text(arg)
        and (match := _TASK_WITH_DEADLINE.fullmatch(arg))
    ):
        day, content = match.groups()
        return {"action": "add", "content": content, "due": day}
    if action in {"添加", *_PRIORITY} and valid_organizer_text(arg):
        args = {"action": "add", "content": arg}
        if action in _PRIORITY:
            args["priority"] = _PRIORITY[action]
            if match := _TASK_WITH_DEADLINE.fullmatch(arg):
                args["due"], args["content"] = match.groups()
        return args
    if (
        action in _TASK_ACTIONS
        and arg.isascii()
        and arg.isdecimal()
        and len(arg) <= _MAX_ID_DIGITS
        and 0 < int(arg) <= _MAX_ITEM_ID
    ):
        return {"action": _TASK_ACTIONS[action], "id": int(arg)}
    return None


_FULL_TODO_RECEIPT = "附上待办变更结果："


def todo_receipt_requested(text: str) -> bool:
    return text.startswith(_FULL_TODO_RECEIPT)


def explicit_telegram_todo_args(text: str) -> dict[str, Any] | None:  # noqa: PLR0911
    """Project one original QQ operation from an explicit same-turn request."""
    if not valid_organizer_text(text):
        return None
    text = text.removeprefix(_FULL_TODO_RECEIPT)
    if literal := literal_organizer_args("todos", text):
        return literal
    match = re.fullmatch(r"用待办工具[：:] *(.*)", text, re.DOTALL)
    if match is None:
        return None
    command = f"{TASK_COMMAND} {match[1].strip()}"
    if command == _TASK_CLEAR:
        return {"action": "clear_done"}
    limited = _LIMITED_LIST.fullmatch(command)
    mode = _TASK_LIST_COMMANDS.get(limited[1] if limited else command)
    if mode in {"pending", "all"}:
        limit = int(limited[2]) if limited else 20
        if limit > _LIST_MAX:
            return None
        return {"action": "list", "include_done": mode == "all", "limit": limit}
    return _parse_task_action(command)


def explicit_telegram_todo_title(text: str) -> str | None:
    """Recognize only a direct, single-line request and bind its literal title."""
    match = _EXPLICIT_ADD.fullmatch(text.strip())
    title = match["title"].strip() if match is not None else ""
    return title if title and title.isprintable() else None


def _next_todo_id(record: dict[str, Any], minimum: int) -> int:
    next_id = record.get("next_todo_id", minimum)
    if type(next_id) is not int or not minimum <= next_id <= _MAX_ITEM_ID + 1:
        raise ToolError("待办编号不可用，未修改任何内容。", code=ERROR_INVALID_ARGS)
    return next_id


def _sync_status(
    record: dict[str, Any], todo: dict[str, Any], source_message_id: int | None,
) -> None:
    # QQ sets the current minute on done (also on repeated done) and
    # removes it on undo. Keep no second clock or guessed legacy timestamps.
    row = next(row for row in record["items"] if row["id"] == todo["id"])
    row["done"] = todo["done"]
    if "done_at" in todo:
        row["done_at"] = todo["done_at"]
    else:
        row.pop("done_at", None)
    if source_message_id is not None:
        row["last_task_status_message_id"] = source_message_id


def _apply_telegram_task_change(  # noqa: C901, PLR0913 - one atomic organizer update
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    args: dict[str, Any],
    *,
    source_message_id: int | None = None,
    source_chat_id: int | None = None,
    bound_request: bool = False,
    expected_task: TelegramAgendaItem | None = None,
) -> tuple[int, str, dict[str, Any]]:
    local_now = now.astimezone(_BEIJING) if now.tzinfo is not None else now
    changed: tuple[int, str, dict[str, Any]] | None = None

    def change(record: dict[str, Any]) -> dict[str, Any]:  # noqa: C901
        nonlocal changed
        items = _parse_items(record.get("items"))
        if items is None:
            msg = "现有日程无法读取，未修改任何内容。"
            raise ToolError(msg, code=ERROR_INVALID_ARGS)
        if expected_task is not None and expected_task not in items:
            raise ToolError("待办已变化，请刷新后再试。", code=ERROR_DUPLICATE)
        if bound_request:
            last = record.get("last_bound_todo_message_id", 0)
            if (
                type(last) is not int
                or source_message_id is None
                or source_message_id <= last
            ):
                raise ToolError("这条待办操作已处理或已过时。", code=ERROR_DUPLICATE)
            record = {**record, "last_bound_todo_message_id": source_message_id}
        shared = _todo_record(items)
        next_id = shared["next_id"] = _next_todo_id(record, shared["next_id"])
        if args["action"] == "add":
            if source_message_id is not None and any(
                row.get("source_message_id") == source_message_id
                and row.get("source_chat_id") == source_chat_id
                for row in record["items"]
            ):
                msg = "这条消息已经添加过待办。"
                raise ToolError(msg, code=ERROR_DUPLICATE)
            if shared["next_id"] > _MAX_ITEM_ID:
                msg = "待办编号已用尽，不能再添加待办。"
                raise ToolError(msg, code=ERROR_QUOTA)
            result = todos_for_record(shared, args, local_now)
            added = result["added"]
            due = (
                datetime.fromisoformat(f"{added['due']}T23:59:59").replace(tzinfo=_BEIJING)
                if added.get("due") else None
            )
            task = TelegramAgendaItem(
                added["id"], "task", added["content"], due, done=False,
                priority=str(args.get("priority", "normal")),
            )
            changed = (task.item_id, task.title, result)
            row = _agenda_row(task)
            if source_message_id is not None:
                row["source_message_id"] = source_message_id
                if source_chat_id is not None:
                    row["source_chat_id"] = source_chat_id
            return {
                **record,
                "items": [*record["items"], row],
                "next_todo_id": shared["next_id"],
            }
        item_id = args["id"]
        if source_message_id is not None and any(
            row["id"] == item_id
            and source_message_id <= row.get("last_task_status_message_id", 0)
            for row in record["items"]
        ):
            raise ToolError("这条待办操作已经处理或已过时。", code=ERROR_DUPLICATE)
        result = todos_for_record(shared, args, local_now)
        changed = (item_id, "", result)
        if args["action"] == "delete":
            return {
                **record,
                "items": [row for row in record["items"] if row["id"] != item_id],
                "next_todo_id": next_id,
            }
        todo = result["todo"]
        _sync_status(record, todo, source_message_id)
        return record

    if not update_telegram_agenda_record(root, scope, change) or changed is None:
        msg = "暂时无法保存待办，请稍后再试。"
        raise ToolError(msg, code=ERROR_UPSTREAM)
    return changed


def change_telegram_todo_status(
    root: Path, scope: TelegramTextHistoryKey, now: datetime, task: TelegramAgendaItem
) -> None:
    """按本人确认过的任务快照完成或恢复，不覆盖并发的私聊修改。"""
    if task.kind != "task":
        raise ToolError("提醒不能作为待办完成。", code=ERROR_INVALID_ARGS)
    _apply_telegram_task_change(
        root, scope, now,
        {"action": "undo" if task.done else "done", "id": task.item_id},
        expected_task=task,
    )


def add_telegram_private_todo(  # noqa: PLR0913 - optional native receipt scope
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    args: Mapping[str, object],
    *,
    source_message_id: int | None = None,
    source_chat_id: int | None = None,
) -> int:
    """Append through the original organizer and return only the committed ID.

    The caller supplies the trusted root and authorizes this exact private scope
    and this explicit add request. The tool supplies only an add and its text;
    the trusted native message ID, scoped by chat when called from a group,
    avoids repeats of the same request.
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
    item_id, _, _ = _apply_telegram_task_change(
        root,
        scope,
        now,
        {"action": "add", "content": content},
        source_message_id=source_message_id,
        source_chat_id=source_chat_id,
    )
    return item_id


def telegram_pending_todos_for_worker(
    root: Path, scope: TelegramTextHistoryKey, now: datetime,
) -> dict[str, Any] | None:
    """Take a bounded QQ pending view of this authorized Telegram agenda."""
    items = load_telegram_private_agenda(root, scope)
    if items is None:
        return None
    result = todos_for_record(
        _todo_record(items), {"action": "list", "limit": 10},
        now.astimezone(_BEIJING),
    )
    return {
        "pending": result["pending"],
        "todos": [
            {k: row[k] for k in ("content", "due", "overdue") if k in row}
            for row in result["todos"]
        ],
    }


def run_scoped_todo(  # noqa: PLR0913 - owner may separately request a full receipt
    root: Path, scope: TelegramTextHistoryKey, args: dict[str, Any],
    now: datetime, message_id: int, *, full_receipt: bool = False,
) -> dict[str, Any]:
    """Only the separately projected arguments reach this bound QQ organizer."""
    action = args["action"]
    if action == "list":
        items = load_telegram_private_agenda(root, scope)
        return todos_for_record(
            _todo_record(items or ()), args, now.astimezone(_BEIJING),
        )
    if action == "clear_done":
        return {
            "preview": _manage_completed_tasks(root, scope, now, None, None),
            "written": False,
        }
    if action not in {"add", "done", "undo", "delete"}:
        raise ToolError("待办操作不支持。", code=ERROR_INVALID_ARGS)
    item, _, result = _apply_telegram_task_change(
        root, scope, now, args, source_message_id=message_id, bound_request=True,
    )
    return result if full_receipt else {"id": item, "action": action, "written": True}


def _clear_signature(scope: TelegramTextHistoryKey, ids: tuple[int, ...]) -> str:
    identity = (scope.bot_id, scope.actor.user.platform_id, scope.actor.storage_user_id)
    return sha256(repr((identity, ids)).encode()).hexdigest()[:16]


def _manage_completed_tasks(
    root: Path, scope: TelegramTextHistoryKey, now: datetime, token: str | None,
    message_id: int | None,
) -> str:
    def selected(items: tuple[TelegramAgendaItem, ...]) -> tuple[int, ...]:
        return tuple(sorted(
            item.item_id for item in items if item.kind == "task" and item.done
        ))

    if token is None:
        items = load_telegram_private_agenda(root, scope)
        ids = selected(items or ())
        if not ids:
            return "没有已完成的待办可以清理。"
        return (
            f"将删除 {len(ids)} 条已完成待办，不影响未完成待办或提醒。"
            f"要继续请发送：{TASK_COMMAND} 确认清理 {_clear_signature(scope, ids)}"
        )

    cleared = 0

    def change(record: dict[str, Any]) -> dict[str, Any]:
        nonlocal cleared
        items = _parse_items(record.get("items"))
        last = record.get("last_clear_todo_message_id", 0)
        if (
            items is None or type(last) is not int
            or message_id is None or message_id <= last
        ):
            raise ToolError("该清理确认已失效，请重新预览。", code=ERROR_INVALID_ARGS)
        ids = selected(items)
        if not ids or token != _clear_signature(scope, ids):
            raise ToolError("已完成待办有变化，请重新预览。", code=ERROR_INVALID_ARGS)
        shared = _todo_record(items)
        next_id = _next_todo_id(record, shared["next_id"])
        cleared = todos_for_record(shared, {"action": "clear_done"}, now)["cleared"]
        retained = {row["id"] for row in shared["todos"]}
        return {
            **record,
            "items": [
                row for row in record["items"]
                if row["kind"] == "reminder" or row["id"] in retained
            ],
            "next_todo_id": next_id,
            "last_clear_todo_message_id": message_id,
        }

    try:
        if update_telegram_agenda_record(root, scope, change):
            return f"已清理 {cleared} 条已完成待办。"
    except ToolError as exc:
        return str(exc)
    return "清理未完成，请重新查看待办。"


def update_telegram_tasks(  # noqa: PLR0911 - native owner actions
    root: Path,
    scope: TelegramTextHistoryKey,
    now: datetime,
    text: str,
    *,
    source_message_id: int | None = None,
) -> str:
    """Run explicit Telegram task commands through the same organizer as QQ."""
    normalized = " ".join(text.split())
    if normalized == _TASK_CLEAR:
        return _manage_completed_tasks(root, scope, now, None, source_message_id)
    if confirmation := _CONFIRM_CLEAR.fullmatch(normalized):
        return _manage_completed_tasks(
            root, scope, now, confirmation[1], source_message_id,
        )
    listing = _LIMITED_LIST.fullmatch(normalized)
    if mode := _TASK_LIST_COMMANDS.get(listing[1] if listing else normalized):
        items = load_telegram_private_agenda(root, scope)
        if items is None:
            return "暂无可读取的日程。可以用 /待办 添加 内容 创建第一条待办。"
        record = _todo_record(items)
        include_completed = mode != "pending"
        result = todos_for_record(
            record,
            # Sorting puts pending first: filter the full set, not its first page.
            {
                "action": "list", "limit": len(record["todos"]),
                "include_done": include_completed,
            },
            now.astimezone(_BEIJING),
        )
        by_id = {item.item_id: item for item in items if item.kind == "task"}
        listed = tuple(
            by_id[row["id"]]
            for row in result["todos"]
            if mode != "completed" or row["done"]
        )
        limit = int(listing[2]) if listing else _LIST_LIMIT
        if limit > _LIST_MAX:
            return _TASK_HELP
        return _format_agenda_items(
            listed, include_completed=include_completed, limit=limit,
        )
    args = _parse_task_action(text)
    if args is None:
        return _TASK_HELP
    try:
        item_id, title, _ = _apply_telegram_task_change(
            root,
            scope,
            now,
            args,
            source_message_id=(
                source_message_id
                if args["action"] != "add" or args.keys() - {"action", "content"}
                else None
            ),
        )
    except ToolError as exc:
        return str(exc)
    if args["action"] == "add":
        day = args.get("due")
        suffix = f"（{day} 北京时间截止，不会发送提醒）。" if day else ""
        priority = (
            f"【{PRIORITY_LABELS[args['priority']]}】" if "priority" in args else ""
        )
        return f"已添加待办 #{item_id}：{priority}{title}{suffix}"
    verb = {"done": "完成", "undo": "恢复", "delete": "删除"}[args["action"]]
    return f"已{verb}待办 #{item_id}。"
