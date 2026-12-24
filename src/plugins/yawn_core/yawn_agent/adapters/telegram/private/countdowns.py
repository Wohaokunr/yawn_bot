"""Scoped Telegram countdown input and output for the QQ organizer."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from src.plugins.yawn_core.yawn_agent.private.organizer import countdowns_for_record
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_DUPLICATE,
    ERROR_UPSTREAM,
    ToolError,
)

from .profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    update_telegram_countdown_record,
)

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from .history import TelegramTextHistoryKey

_COMMAND = "/倒数日"
_ADD = re.compile(r"添加(并提醒)? +([0-9]{4}-[0-9]{2}-[0-9]{2})\s*\|\s*(.+)")
_REMOVE = re.compile(r"删除 +([1-9][0-9]{0,10})")
_EXPLICIT_ADD = re.compile(
    r"添加(?:我的)?倒数日[：:] *([0-9]{4}-[0-9]{2}-[0-9]{2}) *\| *(.{1,40})"
)
_EXPLICIT_DELETE = re.compile(r"删除(?:我的)?倒数日 *#? *([1-9][0-9]{0,5}|1000000)")
_BEIJING = ZoneInfo("Asia/Shanghai")
_MAX_DISPLAY = 8
_MAX_TITLE = 40
_HELP = (
    "用法：/倒数日 列表；/倒数日 添加 2099-01-02 | 名称；"
    "/倒数日 添加并提醒 2099-01-02 | 名称；/倒数日 删除 编号。"
    "只有明确写「添加并提醒」才发到日通知，按北京时间。"
)


def is_countdown_command(text: str) -> bool:
    return text.split(maxsplit=1)[:1] == [_COMMAND]


def _countdown_args(text: str) -> dict[str, Any] | None:
    tail = text.split(maxsplit=1)[1:]
    if not tail or tail == ["列表"]:
        return {"action": "list"}
    if text.isprintable() and (match := _ADD.fullmatch(tail[0])):
        notify, day, title = match.groups()
        return {"action": "add", "date": day, "title": title, "notify": bool(notify)}
    if match := _REMOVE.fullmatch(tail[0]):
        return {"action": "delete", "id": int(match[1])}
    return None


def explicit_countdown_args(text: str) -> dict[str, Any] | None:
    if not text.isprintable():
        return None
    if text == "查看我的倒数日":
        return {"action": "list"}
    if match := _EXPLICIT_ADD.fullmatch(text):
        return {"action": "add", "date": match[1], "title": match[2]}
    if match := _EXPLICIT_DELETE.fullmatch(text):
        return {"action": "delete", "id": int(match[1])}
    return None


def _format_line(item: dict[str, Any]) -> str:
    left = item["days_left"]
    state = "今天" if not left else (
        f"还有 {left} 天" if left > 0 else f"已过去 {-left} 天"
    )
    if item["notify"]:
        state += "，到日提醒"
    return f"#{item['id']} {item['title']}（{item['date']}，{state}）"


def _format_listing(result: dict[str, Any]) -> str:
    rows = result["countdowns"]
    if not rows:
        return "你还没有设置倒数日。"
    lines = ["你的倒数日（北京时间）：", *map(_format_line, rows[:_MAX_DISPLAY])]
    if len(rows) > _MAX_DISPLAY:
        lines.append(f"共 {len(rows)} 项，仅显示前 {_MAX_DISPLAY} 项。")
    return "\n".join(lines)


def run_scoped_countdown(  # noqa: PLR0913 - native opt-in is a separate trust boundary
    root: Path, scope: TelegramTextHistoryKey, args: dict[str, Any],
    now: datetime, message_id: int, *,
    allow_native_notice: bool = False,
) -> dict[str, Any]:
    if args.get("action") == "add":
        args = {**args, "notify": allow_native_notice and args.get("notify") is True}
    local_now = now.astimezone(_BEIJING) if now.tzinfo is not None else now

    def mutate(record: dict[str, Any]) -> dict[str, Any]:
        last = record.get("last_request_id", 0)
        if (
            type(last) is not int
            or type(record.get("next_id")) is not int
            or not isinstance(record.get("countdowns"), list)
        ):
            msg = "Invalid countdown record"
            raise ValueError(msg)
        if message_id <= last:
            raise ToolError("这条倒数日操作已处理或已过时。", code=ERROR_DUPLICATE)
        result = countdowns_for_record(record, args, local_now)
        if args.get("notify") is True:
            record["countdowns"][-1]["telegram_notice_approved"] = True
        record["last_request_id"] = message_id
        return result

    try:
        if args["action"] == "list":
            record = read_telegram_private_record(
                root, scope, TelegramPrivateRecord.COUNTDOWNS
            )
            return (
                {"countdowns": []}
                if record is None
                else countdowns_for_record(record, args, local_now)
            )
        return update_telegram_countdown_record(root, scope, mutate)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise ToolError(
            "暂时无法处理倒数日，请稍后重试。", code=ERROR_UPSTREAM
        ) from exc


def handle_telegram_countdown(
    root: Path, scope: TelegramTextHistoryKey, text: str, message_id: int, now: datetime
) -> str:
    args = _countdown_args(text)
    if args is None or message_id < 1:
        return _HELP
    try:
        result = run_scoped_countdown(
            root, scope, args, now, message_id, allow_native_notice=True,
        )
    except ToolError as exc:
        return str(exc)
    if args["action"] == "list":
        return _format_listing(result)
    if args["action"] == "delete":
        return f"已删除倒数日 #{result['deleted']}。"
    added = result["added"]
    detail = (
        "按北京时间在到日 09:00 后通知；免打扰或关闭主动消息时不发。"
        if added["notify"] else "不会发送提醒。"
    )
    return f"已添加倒数日：{_format_line(added)}，{detail}"


def approved_telegram_countdown_notices(
    root: Path, scope: TelegramTextHistoryKey, now: datetime,
) -> list[dict[str, Any]]:
    """Supply only explicitly approved, current-day rows to the QQ planner."""
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.COUNTDOWNS)
    items = (record or {}).get("countdowns")
    if not isinstance(items, list):
        return []
    today = now.date().isoformat()
    return [
        {"id": row["id"], "title": row["title"], "date": today, "notify": True}
        for row in items
        if (
            isinstance(row, dict) and row.get("telegram_notice_approved") is True
            and row.get("notify") is True and row.get("date") == today
            and type(row.get("id")) is int and row["id"] > 0
            and isinstance(row.get("title"), str)
            and 0 < len(row["title"]) <= _MAX_TITLE and row["title"].isprintable()
        )
    ]
