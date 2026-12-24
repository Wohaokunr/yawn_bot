# ruff: noqa: TID252
"""Bind the original QQ notebook to explicit Telegram private requests."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from src.plugins.yawn_core.yawn_agent.private.organizer import notes_for_record
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_DUPLICATE,
    ERROR_UPSTREAM,
    ToolError,
)

from ..organizer_args import literal_organizer_args, valid_organizer_text
from .profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    update_telegram_notes_record,
)

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from .history import TelegramTextHistoryKey

_TAG = r"(?:【(?P<tag>[^【】]{1,12})】)?"
_ADD = re.compile(rf"保存(?:我的)?笔记{_TAG} *[：:] *(?P<body>.{{1,300}})", re.DOTALL)
_LIMIT = r"(?: +最近(?P<limit>[1-9][0-9]?)条)?"
_DIRECTORY_REQUEST = "附上笔记总数和全部标签："
_SEARCH = re.compile(
    rf"搜索(?:我的)?笔记{_TAG}{_LIMIT} *[：:] *(?P<body>.{{1,30}})", re.DOTALL,
)
_LIST = re.compile(rf"查看我的笔记{_TAG}{_LIMIT}")
_MAX_LIST = 30
_EDIT = re.compile(r"(删除|置顶|取消置顶)(?:我的)?笔记 *#? *([1-9][0-9]{0,6})")
_ACTIONS = {"删除": "delete", "置顶": "pin", "取消置顶": "unpin"}
_READ_ACTIONS = frozenset({"list", "search"})
_MAX_ID = 1_000_000
_BEIJING = ZoneInfo("Asia/Shanghai")


def notebook_directory_requested(text: str) -> bool:
    return text.startswith(_DIRECTORY_REQUEST)


def explicit_notes_args(
    text: str, *, private_owner: bool = False,
) -> dict[str, Any] | None:
    if not (valid_organizer_text(text) if private_owner else text.isprintable()):
        return None
    directory = private_owner and notebook_directory_requested(text)
    if directory:
        text = text.removeprefix(_DIRECTORY_REQUEST)
    if private_owner and (literal := literal_organizer_args("notes", text)):
        return literal if not directory or literal["action"] in _READ_ACTIONS else None
    for pattern, action, field in (
        (_ADD, "add", "content"),
        (_SEARCH, "search", "keyword"),
        (_LIST, "list", "limit"),
    ):
        if match := pattern.fullmatch(text):
            fixed_search = (
                not private_owner and action == "search"
                and match.groupdict().get("limit")
            )
            if fixed_search or (directory and action not in _READ_ACTIONS):
                return None
            return _note_query(match, action, field)
    if not directory and (edit := _EDIT.fullmatch(text)) and int(edit[2]) <= _MAX_ID:
        return {"action": _ACTIONS[edit[1]], "id": int(edit[2])}
    return None


def _note_query(
    match: re.Match[str], action: str, field: str,
) -> dict[str, Any] | None:
    groups = match.groupdict()
    tag = (groups["tag"] or "").strip()
    if groups["tag"] is not None and not tag:
        return None
    args: dict[str, Any] = {"action": action}
    if tag:
        args["tag"] = tag
    if limit := groups.get("limit"):
        if int(limit) > _MAX_LIST:
            return None
        args["limit"] = int(limit)
    if action != "list":
        args[field] = groups["body"]
    return args


def run_scoped_notes(  # noqa: PLR0913 - native chat and message provenance
    root: Path,
    scope: TelegramTextHistoryKey,
    args: dict[str, Any],
    now: datetime,
    message_id: int,
    *,
    source_chat_id: int | None = None,
    include_directory: bool = False,
) -> dict[str, Any]:
    now = now.astimezone(_BEIJING).replace(tzinfo=None) if now.tzinfo else now

    if source_chat_id is not None and args.get("action") != "add":
        msg = "Group requests can only append to the private notebook."
        raise PermissionError(msg)

    def mutate(record: dict[str, Any]) -> dict[str, Any]:
        cursors = record.get("group_request_ids", {})
        if not isinstance(cursors, dict):
            msg = "Invalid notebook request IDs"
            raise TypeError(msg)
        source = str(source_chat_id)
        last = (
            record.get("last_request_id", 0)
            if source_chat_id is None else cursors.get(source, 0)
        )
        next_id = record.get("next_id")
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
        if source_chat_id is None:
            record["last_request_id"] = message_id
        else:
            record["group_request_ids"] = {**cursors, source: message_id}
        return result

    try:
        if args["action"] not in _READ_ACTIONS:
            return update_telegram_notes_record(root, scope, mutate)
        record = read_telegram_private_record(
            root, scope, TelegramPrivateRecord.ORGANIZER_NOTES
        )
        result = notes_for_record(record or {"notes": []}, args, now)
        # A fixed keyword grant (worker, group handoff or ordinary search)
        # never grants the notebook-wide count and unrelated tag directory.
        if include_directory:
            return result
        return {"notes": result["notes"], "matched": result["matched"]}
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise ToolError("暂时无法处理私聊笔记。", code=ERROR_UPSTREAM) from exc
