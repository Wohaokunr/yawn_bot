# ruff: noqa: TID252
"""Bind the original QQ mood tool to an explicit Telegram private request."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from src.plugins.yawn_core.yawn_agent.private.organizer import mood_for_record
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_DUPLICATE,
    ERROR_UPSTREAM,
    ToolError,
)

from ..organizer_args import literal_organizer_args, valid_organizer_text
from .profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    update_telegram_mood_record,
)

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from .history import TelegramTextHistoryKey

_LOG = re.compile(r"记录(?:我的)?心情 *([1-5]) *分(?: *[：:] *(.{1,60}))?", re.DOTALL)
_HISTORY = re.compile(r"查看我的(?:最近 *([1-9][0-9]?) *天)?心情记录")
_MAX_DAYS = 90
_BEIJING = ZoneInfo("Asia/Shanghai")


def explicit_mood_args(text: str) -> dict[str, Any] | None:
    if not valid_organizer_text(text):
        return None
    if literal := literal_organizer_args("mood", text):
        return literal
    if log := _LOG.fullmatch(text):
        args = {"action": "log", "score": int(log[1])}
        return {**args, "note": log[2]} if log[2] else args
    if history := _HISTORY.fullmatch(text):
        days = int(history[1] or 7)
        if days <= _MAX_DAYS:
            return {"action": "history", "days": days}
    return None


def run_scoped_mood(
    root: Path,
    scope: TelegramTextHistoryKey,
    args: dict[str, Any],
    now: datetime,
    message_id: int,
) -> dict[str, Any]:
    now = now.astimezone(_BEIJING).replace(tzinfo=None) if now.tzinfo else now

    def mutate(record: dict[str, Any]) -> dict[str, Any]:
        last = record.get("last_request_id", 0)
        if type(last) is not int or not isinstance(record.get("moods"), list):
            msg = "Invalid mood record"
            raise ValueError(msg)
        if message_id <= last:
            raise ToolError("这条心情记录已处理或已过时。", code=ERROR_DUPLICATE)
        result = mood_for_record(record, args, now)
        record["last_request_id"] = message_id
        return result

    try:
        if args["action"] == "log":
            return update_telegram_mood_record(root, scope, mutate)
        record = read_telegram_private_record(root, scope, TelegramPrivateRecord.MOODS)
        return mood_for_record(record or {"moods": []}, args, now)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise ToolError("暂时无法处理私聊心情记录。", code=ERROR_UPSTREAM) from exc
