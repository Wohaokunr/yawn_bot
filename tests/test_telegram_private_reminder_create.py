"""Private reminder creation uses the real Telegram entry without a model."""

from __future__ import annotations

import json
from datetime import timedelta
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
    from src.plugins.yawn_core.yawn_agent import private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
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
        await bot.handle_event(_event("/提醒 列表", 22))
        assert "2026-12-06 08:20" in sent[-1]["text"]
        assert "报告" in sent[-1]["text"]
    finally:
        matcher.destroy()
    (path,) = tmp_path.rglob("*.json")  # noqa: ASYNC240 - inspect temporary fixture
    saved = json.loads(path.read_text())
    (entry,) = saved["reminders"]
    assert (entry["title"], entry["content"], entry["due"]) == (
        "报告",
        "交报告",
        "2026-12-06 08:20",
    )
    assert entry.get("mode", "notify") == "notify"
    assert saved["telegram_request_ids"] == [20]
    model.assert_not_called()


def test_owner_can_cancel_pending_but_not_already_claimed_reminder(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent import private_organizer, private_schedule
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        update_telegram_reminder_record,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_reminders import (
        handle_telegram_private_reminder as command,
    )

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
