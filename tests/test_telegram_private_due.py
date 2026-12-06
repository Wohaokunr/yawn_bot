"""Use synthetic persisted agendas and explicit UTC polling windows."""

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from test_telegram_private_history import platform, setup

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["platform", "setup"]

_START = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
_STEP = timedelta(minutes=1)


def test_due_reminders_are_scoped_ordered_and_never_replayed_by_adjacent_windows(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_due import (
        select_telegram_private_due,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    own = key()
    end = _START + _STEP
    later = end + _STEP
    assert provision_telegram_private_agenda(
        root,
        own,
        (
            TelegramAgendaItem(9, "reminder", "同一时间第二条", end, done=False),
            TelegramAgendaItem(2, "reminder", "上个窗口", _START, done=False),
            TelegramAgendaItem(3, "task", "只是待办", end, done=False),
            TelegramAgendaItem(4, "reminder", "已完成", end, done=True),
            TelegramAgendaItem(6, "reminder", "同一时间第一条", end, done=False),
            TelegramAgendaItem(7, "reminder", "之后才到期", later, done=False),
        ),
    )
    for other in (key(bot_id=99), key(native_id="24"), key(storage_id=-5)):
        assert provision_telegram_private_agenda(
            root,
            other,
            (TelegramAgendaItem(10, "reminder", "别人的", end, done=False),),
        )
    (root / f"{own.actor.storage_user_id}.json").write_text("QQ", encoding="utf-8")
    snapshot = {p: p.read_bytes() for p in root.rglob("*.json")}

    # An offset timestamp for the same upper bound has the same meaning.
    local_end = end.astimezone(timezone(timedelta(hours=8)))
    due = select_telegram_private_due(root, own, after=_START, through=local_end)
    assert due is not None
    assert [item.item_id for item in due] == [6, 9]
    assert [item.title for item in due] == ["同一时间第一条", "同一时间第二条"]
    assert select_telegram_private_due(root, own, after=_START, through=end) == due

    next_due = select_telegram_private_due(root, own, after=end, through=later)
    assert next_due is not None and [item.item_id for item in next_due] == [7]
    assert snapshot == {p: p.read_bytes() for p in root.rglob("*.json")}


def test_due_selection_rejects_invalid_windows_and_distinguishes_empty(
    setup: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_due import (
        select_telegram_private_due,
    )

    _, key, _ = setup
    root = tmp_path.resolve()
    scope = key()
    end = _START + _STEP
    assert select_telegram_private_due(root, scope, after=_START, through=end) is None
    assert provision_telegram_private_agenda(root, scope, ())
    assert select_telegram_private_due(root, scope, after=_START, through=end) == ()
    assert select_telegram_private_due(root, scope, after=end, through=_START) is None
    assert select_telegram_private_due(root, scope, after=end, through=end) is None
    assert (
        select_telegram_private_due(
            root, scope, after=_START, through=end + timedelta(days=1)
        )
        is None
    )
    assert (
        select_telegram_private_due(
            root, scope, after=_START.replace(tzinfo=None), through=end
        )
        is None
    )
