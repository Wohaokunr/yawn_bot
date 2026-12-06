"""Manage scoped agenda records without scheduling or dispatching."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal

from .telegram_private_profile import (
    TelegramPrivateRecord,
    provision_telegram_private_record,
    read_telegram_private_record,
)

if TYPE_CHECKING:
    from pathlib import Path

    from .telegram_private_history import TelegramTextHistoryKey

_UTC_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MAX_ITEMS = 32
_MAX_TITLE = 160
_MAX_ITEM_ID = 2**31 - 1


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
    pending = [item for item in items if not item.done]
    if not pending:
        return "你没有待办任务或提醒。"
    limit = 8
    lines = ["你的 Telegram 待办与提醒："]
    for item in pending[:limit]:
        label = "提醒" if item.kind == "reminder" else "任务"
        due = f"（{item.due_at:%Y-%m-%d %H:%M} UTC）" if item.due_at else ""
        lines.append(f"• {label}：{item.title}{due}")
    if len(pending) > limit:
        lines.append(f"还有 {len(pending) - limit} 项未显示。")
    return "\n".join(lines)
