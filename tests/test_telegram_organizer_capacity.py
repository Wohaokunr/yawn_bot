"""Native owner actions keep the original QQ quotas in bounded v1 records."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import TYPE_CHECKING, Any

import pytest
from test_telegram_private_history import setup
from test_telegram_private_personal_tools import _client, clock
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import chat, pilot, platform, runtime

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "clock", "pilot", "platform", "runtime", "setup"]


_BASE_RECORD_BYTES = 32_768
_MAX_TELEGRAM_MESSAGE = 4096
_MAX_TODO_PAGE = 30


def _long(label: str, length: int) -> str:
    return label + "🍵" * (length - len(label))


def test_original_todo_quota_coexists_with_all_legacy_reminders(
    setup: Any,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
        load_telegram_private_agenda,
        provision_telegram_private_agenda,
        update_telegram_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private.store import LIMITS

    _, key, _ = setup
    own = key()
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    # Version 1 from before todo resizing, including deliberately nonconsecutive IDs.
    legacy = tuple(
        TelegramAgendaItem(2 * i, "reminder", _long(str(i), 160), now, done=False)
        for i in range(1, 33)
    )
    assert provision_telegram_private_agenda(tmp_path, own, legacy)
    base = max(item.item_id for item in legacy)
    limit = LIMITS["todos"]
    for i in range(1, limit + 1):
        title = _long(str(i), 120)
        assert f"#{base + i}：" in update_telegram_tasks(
            tmp_path,
            own,
            now,
            f"/待办 添加 {title}",
        )
    read = partial(load_telegram_private_agenda, tmp_path, own)
    rows = read()
    assert rows is not None and rows[: len(legacy)] == legacy
    assert [r.item_id for r in rows[len(legacy) :]] == list(
        range(base + 1, base + limit + 1)
    )
    assert f"待办已经有 {limit} 条" in update_telegram_tasks(
        tmp_path, own, now, "/待办 添加 多一条"
    )
    assert read() == rows
    last = base + limit
    assert f"已完成待办 #{last}" in update_telegram_tasks(
        tmp_path, own, now, f"/待办 完成 {last}"
    )
    completed = update_telegram_tasks(tmp_path, own, now, "/待办 已完成 最近30条")
    assert f"任务 #{last}：" in completed and completed.count("• ") == 1
    page = update_telegram_tasks(tmp_path, own, now, "/待办 全部 最近30条")
    assert (
        len(page.encode("utf-16-le")) // 2 <= _MAX_TELEGRAM_MESSAGE
        and 0 < page.count("• ") <= _MAX_TODO_PAGE
    )
    assert "项未显示" in page
    assert (
        update_telegram_tasks(tmp_path, own, now, f"/待办 删除 {last}")
        == f"已删除待办 #{last}。"
    )
    assert f"#{last + 1}：" in update_telegram_tasks(
        tmp_path, own, now, "/待办 添加 补一条"
    )
    assert load_telegram_private_agenda(tmp_path, key(bot_id=13)) is None


@pytest.mark.asyncio
async def test_private_notebook_and_mood_keep_qq_limits_with_full_unicode(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: datetime,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        provision_telegram_private_record,
        read_telegram_private_record,
    )
    from src.plugins.yawn_core.yawn_agent.private.organizer import (
        mood_for_record,
        notes_for_record,
    )
    from src.plugins.yawn_core.yawn_agent.private.store import LIMITS
    from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_QUOTA

    own = _scope("12")
    notes: dict[str, Any] = {"notes": [], "next_id": 1}
    moods: dict[str, Any] = {"moods": []}
    tag = _long("簿", 12)
    for i in range(LIMITS["notes"] - 1):
        notes_for_record(
            notes, {"action": "add", "content": _long(str(i), 300), "tag": tag}, clock
        )
    for i in range(LIMITS["moods"]):
        mood_for_record(
            moods, {"action": "log", "score": 3, "note": _long(str(i), 60)}, clock
        )
    write = partial(provision_telegram_private_record, tmp_path, own)
    read = partial(read_telegram_private_record, tmp_path, own)
    assert write(TelegramPrivateRecord.ORGANIZER_NOTES, notes)
    # A previous v1 JSON writer may have escaped every supplementary character.
    # This must load as the same record and permit the next native owner write.
    directory = tmp_path / "telegram" / "private_organizer_notes"
    (notebook,) = directory.rglob("*.json")
    notebook.write_text(json.dumps({"version": 1, **notes}), encoding="utf-8")
    assert read(TelegramPrivateRecord.ORGANIZER_NOTES) == {"version": 1, **notes}
    assert write(TelegramPrivateRecord.MOODS, moods)
    assert len(json.dumps(moods, ensure_ascii=False).encode()) > _BASE_RECORD_BYTES

    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    try:
        content = _long("末", 300)
        args = {"action": "add", "content": content, "tag": tag}
        request = f"保存我的笔记【{tag}】：{content}"
        saved = await ask(request, "notes", args)
        assert saved["result"]["saved"]["id"] == LIMITS["notes"]
        prior = read(TelegramPrivateRecord.ORGANIZER_NOTES)
        assert (
            prior
            and prior["notes"][:-1] == notes["notes"]
            and prior["notes"][-1]["content"] == content
        )
        excess = await ask(request, "notes", args)
        assert not excess["ok"] and excess["error_code"] == ERROR_QUOTA
        assert read(TelegramPrivateRecord.ORGANIZER_NOTES) == prior
        newest = _long("新", 60)
        args = {"action": "log", "score": 4, "note": newest}
        result = await ask(f"记录我的心情 4 分：{newest}", "mood", args)
        assert result["result"]["logged"]["note"] == newest
        stored = read(TelegramPrivateRecord.MOODS)
        assert stored and len(stored["moods"]) == LIMITS["moods"]
        assert stored["moods"][:-1] == moods["moods"][1:]
        assert stored["moods"][-1]["note"] == newest
    finally:
        matcher.destroy()


def test_scheduled_reminder_quota_counts_claims_but_not_the_qq_run_ledger(
    setup: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: datetime,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        provision_telegram_private_record,
        read_telegram_private_record,
        update_telegram_reminder_record,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.reminders import (
        handle_telegram_private_reminder,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule as private_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.private.store import LIMITS
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    _, key, _ = setup
    own = key()
    limit = LIMITS["reminders"]
    settings = ScheduleSettings(private_max_active=limit)
    monkeypatch.setattr(private_organizer, "_schedule_settings", lambda: settings)
    record: dict[str, Any] = {"next_id": 1, "reminders": []}
    for i in range(1, limit):
        private_organizer.add_reminder(
            record,
            {
                "content": _long(str(i), 120),
                "title": _long("早", 40),
                "in_minutes": 2 if i == 1 else 20,
            },
            clock,
        )
    assert provision_telegram_private_record(
        tmp_path, own, TelegramPrivateRecord.REMINDERS, record
    )
    command = partial(handle_telegram_private_reminder, tmp_path, own)
    read = partial(
        read_telegram_private_record, tmp_path, own, TelegramPrivateRecord.REMINDERS
    )
    command_text = "/提醒 创建 容量 | 一次 2026-12-09 10:20 | "
    assert "已设置" in command(command_text + "最后一个", 1, clock)
    assert "已暂停提醒 #2" in command("/提醒 暂停 2", 2, clock)
    prior = read()
    assert prior is not None
    assert len(prior["reminders"]) == limit
    assert f"提醒已经有 {limit} 条" in command(command_text + "另一个", 2, clock)
    assert read() == prior
    update = partial(update_telegram_reminder_record, tmp_path, own)
    due = clock + timedelta(minutes=2)
    (claimed,) = private_schedule.claim_due(update, due)
    assert claimed.item_id == 1
    assert f"提醒已经有 {limit} 条" in command(command_text + "另一个", 3, clock)
    assert (
        update(
            lambda data: private_schedule.finish(
                data, claimed, "sent", due, retry_limit=0
            )
        )
        == "sent"
    )
    assert "已设置" in command(command_text + "另一个", 4, clock)
    final = read()
    assert (
        final
        and len(final["reminders"]) == limit
        and final["reminders"][-1]["id"] == limit + 1
    )
    assert private_schedule.recent_run_receipts(final, 1)[0]["result"] == "sent"
    # A later lower operator policy remains effective, without trimming old entries.
    settings.private_max_active = 5
    assert "提醒已经有 5 条" in command(command_text + "新项", 5, clock)
    assert read() == final


def test_byte_allowance_is_finite_and_leaves_unrelated_records_at_32k(
    setup: Any,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord as Kind,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        provision_telegram_private_record,
        read_telegram_private_record,
        update_telegram_countdown_record,
    )

    _, key, _ = setup
    own = key()
    write = partial(provision_telegram_private_record, tmp_path, own)
    padded = {"padding": "a" * _BASE_RECORD_BYTES}
    for kind in (
        Kind.PROFILE,
        Kind.NOTE,
        Kind.SHARED_NOTE,
        Kind.COUNTDOWNS,
        Kind.TASKS,
    ):
        assert not write(kind, padded)
    assert write(Kind.COUNTDOWNS, {"countdowns": [], "next_id": 1})
    with pytest.raises(OSError):
        update_telegram_countdown_record(tmp_path, own, lambda row: row.update(padded))
    assert read_telegram_private_record(tmp_path, own, Kind.COUNTDOWNS) == {
        "version": 1,
        "countdowns": [],
        "next_id": 1,
    }
    for kind in (Kind.AGENDA, Kind.ORGANIZER_NOTES, Kind.MOODS, Kind.REMINDERS):
        assert not write(kind, {"padding": "a" * (3 * 1024 * 1024)})
