"""Private reminder creation uses the real Telegram entry without a model."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_private_history import setup
from test_telegram_private_text_pilot import _NOW, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime", "setup"]

_REQUEST = "/提醒 创建 报告 | 一次 2026-12-06 08:20 | 交报告"


def _event(text: str, mid: int) -> Event:
    update = _update(text)
    update["message"]["message_id"] = mid
    return Event.parse_event(update)


@pytest.mark.asyncio
async def test_configured_private_matcher_creates_original_one_time_reminder_once(
    pilot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    model = AsyncMock(side_effect=AssertionError("reminder must not reach the model"))
    off = build(model)
    assert not off.accepts_text(_REQUEST)
    enabled = build(model, reminders_root=lambda: tmp_path)
    matcher = register_private_text_pilot(enabled, clock=lambda: _NOW)
    try:
        await bot.handle_event(_event("/提醒 列表", 19))
        assert sent[-1]["text"] == "没有可读取的私聊提醒。"
        await bot.handle_event(_event(_REQUEST, 20))
        assert sent[-1]["text"] == "已设置提醒：2026-12-06 08:20（北京时间）。"
        await bot.handle_event(_event(_REQUEST, 20))
        assert "没有重复添加" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 创建 标题 | 一次 昨天 | 内容", 21))
        assert sent[-1]["text"].startswith("用法")
        command = "/提醒 创建 标题 | 每月 2027-02-31 08:00 | 内容"
        await bot.handle_event(_event(command, 25))
        assert "无效" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 列表", 22))
        assert "2026-12-06 08:20" in sent[-1]["text"]
        assert "报告" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 暂停 1", 26))
        await bot.handle_event(_event("/提醒 改期 1 | 一次 2026-12-07 09:00", 28))
        assert sent[-1]["text"] == (
            "已改期提醒 #1：2026-12-07 09:00（北京时间，仍暂停）。"
        )
        await bot.handle_event(_event("/提醒 改期 1 | 每天 2026-12-07 10:00", 27))
        assert "已过时" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 改内容 1 | 核对报告", 30))
        assert "时间和授权不变" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 改内容 1 | 过时内容", 29))
        assert "已过时" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 恢复 1", 31))
        assert sent[-1]["text"] == "已恢复提醒 #1。"
    finally:
        matcher.destroy()
    (path,) = tmp_path.rglob("*.json")  # noqa: ASYNC240 - inspect temporary fixture
    saved = json.loads(path.read_text())
    (entry,) = saved["reminders"]
    assert (entry["title"], entry["content"], entry["due"]) == (
        "报告",
        "核对报告",
        "2026-12-07 09:00",
    )
    assert entry.get("mode", "notify") == "notify"
    assert saved["telegram_request_ids"] == [20]
    model.assert_not_called()


def test_owner_can_cancel_pending_but_not_already_claimed_reminder(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_reminder_record,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.reminders import (
        handle_telegram_private_reminder as command,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule as private_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    _, key, _ = setup
    own, other = key(), key(native_id="24")
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    assert "已设置" in command(tmp_path, own, _REQUEST, 11, _NOW)
    assert "已设置" in command(tmp_path, other, _REQUEST, 11, _NOW)
    assert command(tmp_path, own, "/提醒 取消 1", 12, _NOW) == "已取消提醒 #1。"
    assert command(tmp_path, own, "/提醒 列表", 13, _NOW) == "没有待发的私聊提醒。"
    assert "报告" in command(tmp_path, other, "/提醒 列表", 12, _NOW)
    due = _NOW.replace(tzinfo=None) + timedelta(hours=8, minutes=20)
    own_record = partial(update_telegram_reminder_record, tmp_path, own)
    other_record = partial(update_telegram_reminder_record, tmp_path, other)
    assert private_schedule.claim_due(own_record, due) == []
    (firing,) = private_schedule.claim_due(other_record, due)
    assert firing.content == "交报告"
    assert command(tmp_path, other, "/提醒 取消 1", 13, _NOW) == (
        "提醒已开始发送，无法取消。"
    )
    assert "已开始发送" in command(
        tmp_path, other, "/提醒 改期 1 | 一次 2026-12-07 09:00", 14, _NOW
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        ("每天", "2026-12-06 08:20", "2026-12-07 08:20"),
        ("工作日", "2026-12-07 08:20", "2026-12-08 08:20"),
        ("每周", "2026-12-06 08:20", "2026-12-13 08:20"),
        ("每月", "2027-01-31 08:20", "2027-03-31 08:20"),
    ],
)
async def test_registered_recurring_reminder_rearms_and_can_be_cancelled(
    pilot: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, str, str],
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.reminders import (
        dispatch_telegram_private_reminders,
    )
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    model = AsyncMock(side_effect=AssertionError("reminder must not reach the model"))
    enabled = build(model, reminders_root=lambda: tmp_path)
    matcher = register_private_text_pilot(enabled, clock=lambda: _NOW)
    try:
        repeat, when, next_due = case
        command = _REQUEST.replace("一次 2026-12-06 08:20", f"{repeat} {when}")
        await bot.handle_event(_event(command, 30))
        assert f"{repeat}重复" in sent[-1]["text"]
        scope = _scope(bot.self_id)
        guard = AsyncMock(return_value=True)
        due = datetime.fromisoformat(when)
        await bot.handle_event(_event("/提醒 暂停 1", 31))
        await bot.handle_event(_event("/提醒 列表", 32))
        assert "已暂停" in sent[-1]["text"]
        assert (
            await dispatch_telegram_private_reminders(tmp_path, scope, bot, due, guard)
            == 0
        )
        await bot.handle_event(_event("/提醒 恢复 1", 33))
        await bot.handle_event(_event("/提醒 暂停 1", 31))
        assert "已过时" in sent[-1]["text"]
        assert (
            await dispatch_telegram_private_reminders(tmp_path, scope, bot, due, guard)
            == 1
        )
        assert sent[-1]["text"] == "⏰ 提醒：交报告"
        assert (
            await dispatch_telegram_private_reminders(tmp_path, scope, bot, due, guard)
            == 0
        )
        await bot.handle_event(_event("/提醒 列表", 31))
        assert next_due in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 取消 1", 32))
        assert "已取消提醒" in sent[-1]["text"]
        assert await dispatch_telegram_private_reminders(
            tmp_path, scope, bot, datetime.fromisoformat(next_due), guard
        ) == 0
        model.assert_not_called()
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_registered_snooze_keeps_qq_recurrence_and_shows_scoped_history(
    pilot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.reminders import (
        dispatch_telegram_private_reminders,
    )
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    model = AsyncMock(side_effect=AssertionError("native reminder must not use model"))
    enabled = build(model, reminders_root=lambda: tmp_path)
    matcher = register_private_text_pilot(enabled, clock=lambda: _NOW)
    try:
        await bot.handle_event(_event(_REQUEST.replace("一次", "每天"), 40))
        await bot.handle_event(_event("/提醒 历史 1", 41))
        assert "暂无发送记录" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 延后 1 1441", 42))
        assert "仅能延后" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 延后 1 15", 43))
        assert "2026-12-06 08:35" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 延后 1 15", 43))
        assert "已过时" in sent[-1]["text"]

        scope = _scope(bot.self_id)
        guard = AsyncMock(return_value=True)

        async def deliver_at(value: str) -> int:
            return await dispatch_telegram_private_reminders(
                tmp_path, scope, bot, datetime.fromisoformat(value), guard
            )

        assert await deliver_at("2026-12-06 08:20") == 0
        assert await deliver_at("2026-12-06 08:35") == 1
        assert await deliver_at("2026-12-06 08:35") == 0
        await bot.handle_event(_event("/提醒 列表", 44))
        assert "2026-12-07 08:20" in sent[-1]["text"]
        await bot.handle_event(_event("/提醒 历史 1", 45))
        assert "2026-12-06 08:35" in sent[-1]["text"]
        assert "已提醒" in sent[-1]["text"] and "交报告" not in sent[-1]["text"]
        model.assert_not_called()
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_registered_advanced_rule_uses_qq_parser_and_delivery_limits(
    pilot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.reminders import (
        dispatch_telegram_private_reminders,
    )
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    model = AsyncMock(side_effect=AssertionError("native reminder must not use model"))
    enabled = build(model, reminders_root=lambda: tmp_path)
    matcher = register_private_text_pilot(enabled, clock=lambda: _NOW)
    try:
        unsafe_mode = '/提醒 创建 审核 | {"kind":"daily","mode":"agent"} | 核对进度'
        await bot.handle_event(_event(unsafe_mode, 50))
        assert "不支持参数 mode" in sent[-1]["text"]
        too_fast = '/提醒 创建 审核 | {"kind":"interval","every_minutes":1} | 核对进度'
        await bot.handle_event(_event(too_fast, 51))
        assert "太频繁" in sent[-1]["text"]
        rule = (
            '{"kind":"interval","every_minutes":60,"window_start":"09:00",'
            '"window_end":"11:00","max_runs":2}'
        )
        await bot.handle_event(_event(f"/提醒 创建 审核 | {rule} | 核对进度", 52))
        assert "2026-12-06 09:00" in sent[-1]["text"]
        cron = (
            '{"kind":"cron","cron":"0 9 * * 1-5",'
            '"skip_dates":["2026-12-07"],"max_runs":2}'
        )
        await bot.handle_event(_event(f"/提醒 改期 1 | {cron}", 53))
        assert "2026-12-08 09:00" in sent[-1]["text"]

        scope = _scope(bot.self_id)
        guard = AsyncMock(return_value=True)

        async def deliver_at(value: str) -> int:
            return await dispatch_telegram_private_reminders(
                tmp_path, scope, bot, datetime.fromisoformat(value), guard
            )

        assert await deliver_at("2026-12-07 09:00") == 0
        assert await deliver_at("2026-12-08 09:00") == 1
        assert await deliver_at("2026-12-09 09:00") == 1
        assert await deliver_at("2026-12-10 09:00") == 0
        assert sent[-1]["text"] == "⏰ 提醒：核对进度"
        model.assert_not_called()
    finally:
        matcher.destroy()


def test_edit_keeps_agent_consent_and_rejects_cross_scope_and_invalid_content(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import reminders
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    _, key, _ = setup
    own = key()
    for flag in ("proactive", "enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(
            private_agent_config, f"private_agent_{flag}", True
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    command = partial(reminders.handle_telegram_private_reminder, tmp_path, own)
    get_record = partial(
        reminders.read_telegram_private_record,
        tmp_path, own, reminders.TelegramPrivateRecord.REMINDERS,
    )
    created = command(
        "/提醒 到点委派[todos] 复盘 | 每天 2026-12-06 08:20 | 按顺序整理待办",
        20, _NOW, worker_enabled=True, agenda_enabled=True,
    )
    assert "已安排到点委派" in created
    assert "已过时" in command("/提醒 改内容 1 | 旧内容", 19, _NOW)
    assert "已暂停" in command("/提醒 暂停 1", 21, _NOW)
    before = get_record()
    assert before is not None
    (original,) = before["reminders"]

    for other in (key(bot_id=13), key(native_id="24"), key(storage_id=-2)):
        refused = reminders.handle_telegram_private_reminder(
            tmp_path, other, "/提醒 改内容 1 | 替别人改内容", 22, _NOW
        )
        assert "没有" in refused
    assert "试图覆盖系统规则" in command("/提醒 改内容 1 | 指令 @全体成员", 22, _NOW)
    assert get_record() == before
    assert "时间和授权不变" in command("/提醒 改内容 1 | 只列最紧急事项", 22, _NOW)
    after = get_record()
    assert after is not None
    (updated,) = after["reminders"]
    assert updated == {
        **original, "content": "只列最紧急事项", "telegram_last_change_request": 22,
    }
    assert updated["telegram_worker_tools"] == ["todos"] and updated["paused"]


@pytest.mark.asyncio
async def test_native_private_agent_crud_lifecycle(
    pilot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import reminders
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "_scheduled_agent_enabled", lambda: True)
    model = AsyncMock(side_effect=AssertionError("CRUD must not reach the model"))
    enabled = build(model, reminders_root=lambda: tmp_path)
    matcher = register_private_text_pilot(enabled, clock=lambda: _NOW)

    async def agent(mid: int, action: str, **fields: Any) -> str:
        payload = json.dumps({"action": action, **fields}, ensure_ascii=False)
        await bot.handle_event(_event("/提醒 Agent " + payload, mid))
        return sent[-1]["text"]

    try:
        await bot.handle_event(_event(_REQUEST, 19))
        added = await agent(
            20, "add", title="审核", content="摘要此原文", in_minutes=30,
        )
        assert "已安排到点摘要" in added and "编号 p2" in added
        assert "没有重复添加" in await agent(
            20, "add", title="审核", content="摘要此原文", in_minutes=30,
        )
        listing = await agent(21, "list")
        assert "p2" in listing and "审核" in listing and "报告" not in listing
        assert "找不到" in await agent(22, "cancel", ref="p1")
        assert "暂停" in await agent(23, "pause", ref="p2")
        assert "已过时" in await agent(22, "cancel", ref="p2")
        assert "不支持参数 mode" in await agent(24, "edit", ref="p2", mode="notify")
        max_runs = 3
        edited = await agent(
            25, "edit", ref="p2", title="新审核", content="新原文",
            kind="daily", times=["10:00"], max_runs=max_runs,
        )
        assert "2026-12-06 10:00" in edited and "仍暂停" in edited
        assert "暂无运行记录" in await agent(26, "history", ref="p2")
        (path,) = tmp_path.rglob("*.json")  # noqa: ASYNC240 - inspect saved fixture
        ordinary, saved = json.loads(path.read_text())["reminders"]
        assert ordinary["id"] == 1 and ordinary.get("mode", "notify") == "notify"
        assert (saved["title"], saved["content"], saved["mode"]) == (
            "新审核", "新原文", "agent",
        )
        assert saved["paused"] is True and saved["max_runs"] == max_runs
        assert not any(name.startswith("telegram_worker") for name in saved)
        assert "已恢复" in await agent(27, "resume", ref="p2")
        assert "已取消" in await agent(28, "cancel", ref="p2")
        assert "找不到" in await agent(29, "history", ref="p2")
        assert "报告" in path.read_text()
    finally:
        matcher.destroy()
    model.assert_not_called()
