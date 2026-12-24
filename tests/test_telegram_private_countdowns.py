"""Exercise scoped QQ countdown rules via the registered Telegram DM matcher."""

from datetime import timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _NOW, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_countdowns_use_the_original_organizer_in_the_exact_private_scope(
    pilot: Any, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.countdowns import (
        handle_telegram_countdown,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        read_telegram_private_record,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    now = _NOW - timedelta(hours=1)
    own, other = _scope(bot.self_id), _scope("99")
    command = "/倒数日 添加 2026-12-06 | 交报告"
    other_command = "/倒数日 添加 2026-12-06 | 另一个 Bot 的标题"
    assert "已添加" in handle_telegram_countdown(tmp_path, other, other_command, 1, now)
    model = AsyncMock(side_effect=AssertionError("countdowns are model-free"))
    matcher = register_private_text_pilot(
        build(model, profile_root=tmp_path), clock=lambda: now
    )

    async def send(text: str, mid: int, kind: str = "private") -> None:
        update = _update(text, chat_type=kind)
        update["message"]["message_id"] = mid
        await bot.handle_event(Event.parse_event(update))

    try:
        await send(command, 18, "supergroup")
        assert not sent
        await send("/倒数日", 19)
        assert "还没有" in sent[-1]["text"]
        await send(command, 20)
        assert "交报告（2026-12-06，今天）" in sent[-1]["text"]
        assert "不会发送提醒" in sent[-1]["text"]
        await send(command, 20)
        assert "已过时" in sent[-1]["text"]
        await send("/倒数日 添加 2027-02-29 | 无效日期", 21)
        assert "看不懂" in sent[-1]["text"]
        await send("/倒数日 列表", 22)
        assert "交报告" in sent[-1]["text"] and "另一个" not in sent[-1]["text"]
        profile = read_telegram_private_record(
            tmp_path, own, TelegramPrivateRecord.COUNTDOWNS
        )
        assert profile is not None
        (countdown,) = profile["countdowns"]
        assert countdown["notify"] is False
        await send("/倒数日 删除 1", 23)
        assert "已删除" in sent[-1]["text"]
        await send("/倒数日 列表", 24)
        assert "还没有" in sent[-1]["text"]
        other_listing = handle_telegram_countdown(tmp_path, other, "/倒数日", 25, now)
        assert "另一个" in other_listing
        await send("/倒数日 添加并提醒 2026-12-06 | 到日通知", 26)
        assert "到日 09:00 后通知" in sent[-1]["text"]
        await send("/倒数日 列表", 27)
        assert "到日提醒" in sent[-1]["text"]
        model.assert_not_awaited()
    finally:
        matcher.destroy()
