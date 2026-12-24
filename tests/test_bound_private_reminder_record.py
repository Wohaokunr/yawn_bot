"""Run the original reminder rules against one synthetic owner transaction."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar
from unittest.mock import Mock

import pytest
from test_telegram_private_history import platform, setup

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

__all__ = ["platform", "setup"]

_T = TypeVar("_T")
_NOW = datetime(2026, 12, 7, 16, 0)  # noqa: DTZ001 - original scheduler's naive Beijing clock
_WHEN = _NOW + timedelta(minutes=20)


def test_original_add_and_claim_use_only_the_caller_bound_record(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule as private_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    _, key, _ = setup
    own = key()
    raw = {"next_id": 1, "reminders": []}
    records = {
        identity: deepcopy(raw)
        for identity in (
            own,
            key(bot_id=99),
            key(native_id="24"),
            key(storage_id=-4),
            -1,
        )
    }

    def bound_update(change: Callable[[dict[str, Any]], _T], /) -> _T:
        snapshot = deepcopy(records[own])
        result = change(snapshot)
        records[own] = snapshot
        return result

    forbidden = Mock(side_effect=AssertionError("bound transaction used the QQ store"))
    monkeypatch.setattr(private_organizer.store, "load", forbidden)
    monkeypatch.setattr(private_organizer.store, "update", forbidden)
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    args = {"action": "add", "mode": "notify", "in_minutes": 20, "content": "交报告"}
    receipt = private_organizer.persist_reminder(bound_update, args, _NOW)
    assert receipt["scheduled"]["due"] == "2026-12-07 16:20"
    assert private_organizer.persist_reminder(bound_update, args, _NOW)["reused"]
    assert len(records[own]["reminders"]) == 1
    assert not private_schedule.claim_due(bound_update, _NOW)

    (firing,) = private_schedule.claim_due(bound_update, _WHEN)
    assert firing.item_id == receipt["scheduled"]["id"]
    assert firing.mode == "notify" and firing.planned == _WHEN
    assert not private_schedule.claim_due(bound_update, _WHEN)
    assert all(record == raw for identity, record in records.items() if identity != own)
    forbidden.assert_not_called()


def test_rule_refusal_or_commit_failure_yields_no_stored_reminder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.tools.args import (
        ERROR_INVALID_ARGS,
        ToolError,
    )

    record = {"next_id": 1, "reminders": []}
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)

    def failed_commit(change: Callable[[dict[str, Any]], _T], /) -> _T:
        pending = deepcopy(record)
        change(pending)
        msg = "simulated commit failure"
        raise OSError(msg)

    with pytest.raises(ToolError) as rejected:
        private_organizer.persist_reminder(
            failed_commit, {"content": "交报告", "at": "2026-12-06 16:20"}, _NOW
        )
    assert rejected.value.code == ERROR_INVALID_ARGS
    with pytest.raises(OSError, match="simulated commit failure"):
        private_organizer.persist_reminder(
            failed_commit, {"content": "交报告", "in_minutes": 20}, _NOW
        )
    assert record == {"next_id": 1, "reminders": []}


def test_reminder_due_claim_survives_reopening_the_exact_telegram_record(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        read_telegram_private_record,
        update_telegram_agenda_record,
        update_telegram_reminder_record,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule as private_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    _, key, _ = setup
    own = key()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    assert update_telegram_agenda_record(
        tmp_path, own, lambda record: {**record, "items": [{"title": "课外书"}]},
    )
    bound = partial(update_telegram_reminder_record, tmp_path, own)
    args = {"action": "add", "content": "交报告", "in_minutes": 20}
    first = private_organizer.persist_reminder(bound, args, _NOW)
    reopened = partial(update_telegram_reminder_record, tmp_path, own)
    assert private_organizer.persist_reminder(reopened, args, _NOW)["reused"]
    (firing,) = private_schedule.claim_due(reopened, _WHEN)
    assert firing.item_id == first["scheduled"]["id"]
    assert not private_schedule.claim_due(bound, _WHEN)
    for other in (key(bot_id=99), key(native_id="24"), key(storage_id=-4)):
        assert read_telegram_private_record(
            tmp_path, other, TelegramPrivateRecord.REMINDERS
        ) is None
    agenda = read_telegram_private_record(tmp_path, own, TelegramPrivateRecord.AGENDA)
    assert agenda is not None and agenda["items"] == [{"title": "课外书"}]


def test_existing_corrupt_record_is_not_replaced(
    setup: Any, tmp_path: Path
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        provision_telegram_private_record,
        update_telegram_reminder_record,
    )

    _, key, _ = setup
    scope = key()
    assert provision_telegram_private_record(
        tmp_path, scope, TelegramPrivateRecord.REMINDERS, {"next_id": 0}
    )
    path = next(tmp_path.rglob("*.json"))
    previous = path.read_bytes()
    change = Mock(side_effect=AssertionError("must not use corrupt record"))
    with pytest.raises(OSError, match="Invalid private reminder record"):
        update_telegram_reminder_record(tmp_path, scope, change)
    assert path.read_bytes() == previous
    change.assert_not_called()
