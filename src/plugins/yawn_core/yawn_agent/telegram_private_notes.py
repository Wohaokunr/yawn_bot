"""Bind the original QQ notebook to explicit Telegram private requests."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .private_organizer import notes_for_record
from .telegram_private_profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    update_telegram_notes_record,
)
from .tool_args import ERROR_DUPLICATE, ERROR_UPSTREAM, ToolError

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from .telegram_private_history import TelegramTextHistoryKey

_ADD = re.compile(r"保存(?:我的)?笔记 *[：:] *(.{1,300})")
_SEARCH = re.compile(r"搜索(?:我的)?笔记 *[：:] *(.{1,30})")
_EDIT = re.compile(r"(删除|置顶|取消置顶)(?:我的)?笔记 *#? *([1-9][0-9]{0,6})")
_ACTIONS = {"删除": "delete", "置顶": "pin", "取消置顶": "unpin"}
_READ_ACTIONS = frozenset({"list", "search"})
_MAX_ID = 1_000_000
_BEIJING = ZoneInfo("Asia/Shanghai")


def explicit_notes_args(text: str) -> dict[str, Any] | None:
    if not text.isprintable():
        return None
    if text == "查看我的笔记":
        return {"action": "list"}
    if add := _ADD.fullmatch(text):
        return {"action": "add", "content": add[1]}
    if search := _SEARCH.fullmatch(text):
        return {"action": "search", "keyword": search[1]}
    if (edit := _EDIT.fullmatch(text)) and int(edit[2]) <= _MAX_ID:
        return {"action": _ACTIONS[edit[1]], "id": int(edit[2])}
    return None


def run_scoped_notes(
    root: Path,
    scope: TelegramTextHistoryKey,
    args: dict[str, Any],
    now: datetime,
    message_id: int,
) -> dict[str, Any]:
    now = now.astimezone(_BEIJING).replace(tzinfo=None) if now.tzinfo else now

    def mutate(record: dict[str, Any]) -> dict[str, Any]:
        last, next_id = record.get("last_request_id", 0), record.get("next_id")
        if (
            type(last) is not int
            or type(next_id) is not int
            or next_id < 1
            or not isinstance(record.get("notes"), list)
        ):
            msg = "Invalid notebook record"
            raise ValueError(msg)
        if message_id <= last:
            raise ToolError("这条笔记操作已处理或已过时。", code=ERROR_DUPLICATE)
        result = notes_for_record(record, args, now)
        record["last_request_id"] = message_id
        return result

    try:
        if args["action"] not in _READ_ACTIONS:
            return update_telegram_notes_record(root, scope, mutate)
        record = read_telegram_private_record(
            root, scope, TelegramPrivateRecord.ORGANIZER_NOTES
        )
        result = notes_for_record(record or {"notes": []}, args, now)
        return {"notes": result["notes"], "matched": result["matched"]}
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise ToolError("暂时无法处理私聊笔记。", code=ERROR_UPSTREAM) from exc
