"""Original offer scheduler through synthetic Telegram consent, model and transport."""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

import nonebot
import nonebot.message as nb_message
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]

_NOW = datetime(2026, 12, 7, 16, 0)  # noqa: DTZ001 - scheduler uses Beijing time
_ARRIVED = _NOW - timedelta(hours=4)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", [
        "sent", "default_off", "no_start", "revoked", "interruption", "skip",
        "user_off", "quiet", "disabled_in_flight", "quiet_cleared",
        "reminder_removed", "master_off", "policy_disabled",
    ],
)
async def test_shared_scheduler_proposes_without_tools_only_to_consented_scope(  # noqa: C901, PLR0915 - end-to-end scenario matrix
    pilot: Any,
    chat: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    from src.plugins.yawn_core.data_models.telegram_private_access import (
        TelegramPrivateAccess,
    )
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.telegram_private_access import (
        record_telegram_private_block,
        record_telegram_private_start,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.qq import integration as qq
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        offers as telegram_private_offers,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        handle_telegram_chat_prefs,
        read_telegram_private_record,
        update_telegram_reminder_record,
    )
    from src.plugins.yawn_core.yawn_agent.private import jobs
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.private.proactive import (
        feedback as private_offers,
    )
    from src.plugins.yawn_core.yawn_agent.private.proactive.policy import OfferSettings
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    async with chat.factory() as session:
        conn = await session.connection()
        await conn.run_sync(TelegramPrivateAccess.__table__.create)
        await session.commit()
    if scenario != "no_start":
        async with chat.factory() as session:
            await record_telegram_private_start(
                session, int(bot.self_id), TELEGRAM_ID, 1
            )
            if scenario == "revoked":
                await record_telegram_private_block(
                    session, int(bot.self_id), TELEGRAM_ID, 2
                )

    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS_ROOT", str(tmp_path))
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START", "1")
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_OFFERS", "0" if scenario == "default_off" else "1"
    )
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT",
        f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
    )
    for field in (
        "private_agent_enabled",
        "private_agent_auto_reply",
        "private_agent_proactive",
    ):
        monkeypatch.setattr(private_agent_config, field, True)
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(qq, "get_qq_bots", dict)
    monkeypatch.setattr(jobs, "now_beijing", lambda: _NOW)
    monkeypatch.setattr(telegram_private_offers, "get_bots", lambda: {bot.self_id: bot})
    monkeypatch.setattr(telegram_private_offers, "get_session", chat.factory)
    monkeypatch.setattr(telegram_private_offers, "now_beijing", lambda: _ARRIVED)
    monkeypatch.setattr(telegram_private_offers, "load_settings", OfferSettings)
    monkeypatch.setattr(
        telegram_private_offers, "_ARRIVALS", type(telegram_private_offers._ARRIVALS)()
    )

    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_PROFILE_ROOT", str(tmp_path))
    scope = _scope(bot.self_id)
    if scenario in {"quiet", "quiet_cleared"}:
        assert "已保存" in handle_telegram_chat_prefs(
            tmp_path, scope, "/聊天偏好 免打扰 15:00-08:00", 1,
        )
        if scenario == "quiet_cleared":
            assert "已保存" in handle_telegram_chat_prefs(
                tmp_path, scope, "/聊天偏好 免打扰 关闭", 2,
            )
    if scenario == "user_off":
        assert "已保存" in handle_telegram_chat_prefs(
            tmp_path, scope, "/聊天偏好 主动提议 关闭", 1,
        )
    if scenario == "master_off":
        for mid, change in enumerate(("主动消息 关闭", "主动提议 开启"), 1):
            assert "已保存" in handle_telegram_chat_prefs(
                tmp_path, scope, f"/聊天偏好 {change}", mid,
            )
        status = handle_telegram_chat_prefs(tmp_path, scope, "/聊天偏好 查看", 3)
        assert "主动消息：关闭" in status and "主动提议：开启" in status
    update = partial(update_telegram_reminder_record, tmp_path, scope)
    private_organizer.persist_reminder(
        update, {"title": "报告", "content": "待交的实验报告", "in_minutes": 60}, _NOW
    )
    nb_message.event_preprocessor(
        telegram_private_offers.observe_telegram_private_activity
    )
    # Invoke the registered preprocessor using the real Telegram event route.
    await bot.handle_event(Event.parse_event(_update("收到，谢谢")))
    sent.clear()

    calls = []

    async def complete(messages: Any, tools: Any, *, tool_choice: str) -> Any:
        assert tools == [] and tool_choice == "none"
        assert any(
            "待交的实验报告" in m["content"] for m in messages if m["role"] == "user"
        )
        assert all("QQ secret" not in m["content"] for m in messages)
        assert any("【提议" in m["content"] for m in messages if m["role"] == "system")
        calls.append(messages)
        if scenario == "disabled_in_flight":
            # Change settings without a new activity event: the sender must
            # re-read preferences, rather than relying on the arrival watermark.
            assert "已保存" in handle_telegram_chat_prefs(
                tmp_path, scope, "/聊天偏好 主动提议 关闭", 2,
            )
        if scenario == "reminder_removed":
            update(lambda record: record["reminders"].clear())
        if scenario == "policy_disabled":
            monkeypatch.setattr(
                telegram_private_offers, "load_settings",
                lambda: OfferSettings(enabled=False),
            )
        if scenario == "interruption":
            monkeypatch.setattr(telegram_private_offers, "now_beijing", lambda: _NOW)
            await bot.handle_event(Event.parse_event(_update("我先说一句")))
        content = (
            "【提议:无】"
            if scenario == "skip"
            else "需要我帮你列报告清单吗？【提议:1】"
        )
        return ChatCompletionMessage(role="assistant", content=content)

    monkeypatch.setattr(telegram_private_offers, "_complete", complete)
    await jobs.offer_tick()
    sends = scenario in {"sent", "quiet_cleared"}
    reaches_model = sends or scenario in {
        "interruption", "skip", "disabled_in_flight",
        "reminder_removed", "policy_disabled",
    }
    assert bool(calls) is reaches_model
    assert [m["text"] for m in sent] == (["需要我帮你列报告清单吗？"] if sends else [])
    record = read_telegram_private_record(
        tmp_path, scope, TelegramPrivateRecord.REMINDERS
    )
    assert record is not None
    assert len(record["reminders"]) == (0 if scenario == "reminder_removed" else 1)
    if sends or scenario == "skip":
        (log,) = private_offers.peek(record)["log"]
        assert log["status"] == ("sent" if sends else "skipped")
        await jobs.offer_tick()
        assert len(calls) == 1
        if scenario == "sent":
            replied = _NOW + timedelta(minutes=10)
            monkeypatch.setattr(telegram_private_offers, "now_beijing", lambda: replied)
            monkeypatch.setattr(jobs, "now_beijing", lambda: replied)
            update_event = _update("说个别的")
            update_event["message"]["message_id"] += 1
            await bot.handle_event(Event.parse_event(update_event))
            await jobs.offer_tick()
            fresh = read_telegram_private_record(
                tmp_path, scope, TelegramPrivateRecord.REMINDERS,
            )
            assert fresh and private_offers.stats(fresh)["replied"] == 1
            assert not private_offers.peek(fresh).get("pending")
            assert private_offers.stats(fresh)["accepted"] == 0
    else:
        assert not private_offers.peek(record)["log"]
