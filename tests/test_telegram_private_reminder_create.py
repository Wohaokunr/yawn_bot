"""Private reminder creation uses the real Telegram entry without a model."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_private_text_pilot import _NOW, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]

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
