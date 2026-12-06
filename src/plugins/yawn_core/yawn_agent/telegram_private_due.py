"""Select due Telegram reminders; never schedule, send, or mark them delivered."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta, timezone
from typing import TYPE_CHECKING

from .telegram_private_agenda import load_telegram_private_agenda

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from .telegram_private_history import TelegramTextHistoryKey

_MAX_WINDOW = timedelta(days=1)


@dataclass(frozen=True, slots=True, repr=False)
class TelegramDueReminder:
    item_id: int
    due_at: datetime
    title: str


def select_telegram_private_due(
    root: Path,
    scope: TelegramTextHistoryKey,
    *,
    after: datetime,
    through: datetime,
) -> tuple[TelegramDueReminder, ...] | None:
    """Read only the current authorized scope, over an explicit (after, through] window.

    None means an invalid window or unavailable agenda; () is a valid empty
    result. This read is repeatable, not a delivery claim. A future caller must
    authorize again and track delivery before advancing its private cursor.
    """
    if after.utcoffset() is None or through.utcoffset() is None:
        return None
    try:
        start, end = (value.astimezone(timezone.utc) for value in (after, through))
    except (ValueError, OverflowError):
        return None
    if not timedelta(0) < end - start <= _MAX_WINDOW:
        return None
    items = load_telegram_private_agenda(root, scope)
    if items is None:
        return None
    due = (
        TelegramDueReminder(item.item_id, item.due_at, item.title)
        for item in items
        if item.kind == "reminder"
        and not item.done
        and item.due_at is not None
        and start < item.due_at <= end
    )
    return tuple(sorted(due, key=lambda item: (item.due_at, item.item_id)))
