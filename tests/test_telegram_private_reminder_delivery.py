"""Exercise the original reminder rules through the guarded Telegram sender."""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from test_telegram_private_history import platform, setup

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["platform", "setup"]

_NOW = datetime(2026, 12, 7, 16, 0)  # noqa: DTZ001 - scheduler uses Beijing time
_DUE = _NOW + timedelta(minutes=20)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["sent", "withdrawn", "uncertain", "wrong_bot"])
async def test_scoped_reminder_delivery_reuses_original_due_and_text(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    from src.plugins.yawn_core.yawn_agent import (
        private_organizer,
        private_schedule,
        telegram_private_reminders,
    )
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        TelegramPrivateRecord,
        read_telegram_private_record,
        update_telegram_reminder_record,
    )

    _, key, _ = setup
    own = key()
    wrong = scenario == "wrong_bot"
    bot = SimpleNamespace(self_id=str(own.bot_id + int(wrong)))
    guard = AsyncMock(return_value=True)
    if scenario == "withdrawn":
        guard.side_effect = [True, True, False, False]
    wires = []
    message_text = []

    async def send_native(_self: Any, message: Any, *, before_attempt: Any) -> str:
        if not await before_attempt():
            raise telegram_private_reminders.TelegramOutboundAuthorizationError
        wires.append(message.target)
        message_text.append(message.text)
        if scenario == "uncertain":
            raise OSError
        return "92"

    monkeypatch.setattr(
        telegram_private_reminders.TelegramTextOutbound,
        "send_guarded_private_text",
        send_native,
    )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    update = partial(update_telegram_reminder_record, tmp_path, own)
    private_organizer.persist_reminder(
        update, {"action": "add", "content": "交报告", "in_minutes": 20}, _NOW
    )
    shown = await telegram_private_reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, guard
    )
    assert shown == int(scenario == "sent")
    assert wires == ([own.actor.user] if scenario in {"sent", "uncertain"} else [])
    if wires:
        assert message_text == ["⏰ 提醒：交报告"]
    record = read_telegram_private_record(
        tmp_path, own, TelegramPrivateRecord.REMINDERS
    )
    assert record is not None
    if wrong:
        assert len(record["reminders"]) == 1
        guard.assert_not_called()
    else:
        assert record["reminders"] == []
        assert not private_schedule.claim_due(update, _DUE + timedelta(minutes=5))


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["eligible", "remapped", "revoked", "default_off"])
async def test_original_job_dispatches_only_current_telegram_enrollment_without_qq(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    from unittest.mock import MagicMock, Mock

    from src.plugins.yawn_core.yawn_agent import (
        private_organizer,
        private_scheduler,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_reminders as reminders,
    )
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        update_telegram_reminder_record,
    )

    _, key, _ = setup
    own = key()
    uid = own.actor.user.platform_id
    enabled = scenario != "default_off"
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS", "1" if enabled else "0")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS_ROOT", str(tmp_path))
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT",
        f"{own.bot_id}:{uid}:{own.actor.storage_user_id}",
    )
    for field in (
        "private_agent_enabled",
        "private_agent_auto_reply",
        "private_agent_proactive",
    ):
        monkeypatch.setattr(private_scheduler.private_agent_config, field, True)
    bot = Mock(spec=reminders.Bot)
    bot.self_id = str(own.bot_id)
    bot.adapter = Mock(spec=reminders.Adapter)
    monkeypatch.setattr(reminders, "get_bots", lambda: {bot.self_id: bot})
    monkeypatch.setattr(reminders, "get_session", MagicMock())
    monkeypatch.setattr(
        reminders,
        "telegram_private_allowed",
        AsyncMock(return_value=scenario != "revoked"),
    )
    actor = key(storage_id=-15).actor if scenario == "remapped" else own.actor
    monkeypatch.setattr(
        reminders,
        "resolve_telegram_private_command_actor",
        AsyncMock(return_value=actor),
    )
    wires = []

    async def wire(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((message.target, message.text))
        return "311"

    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", wire
    )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(private_scheduler, "get_bots", dict)
    monkeypatch.setattr(private_scheduler, "now_beijing", lambda: _DUE)
    update = partial(update_telegram_reminder_record, tmp_path, own)
    private_organizer.persist_reminder(
        update, {"action": "add", "content": "交报告", "in_minutes": 20}, _NOW
    )
    await private_scheduler._tick()
    await private_scheduler._tick()
    assert wires == (
        [(own.actor.user, "⏰ 提醒：交报告")] if scenario == "eligible" else []
    )
