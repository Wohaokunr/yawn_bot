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
    bot: Any = SimpleNamespace(self_id=str(own.bot_id + int(wrong)))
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

    history = "/提醒 历史 1"
    receipt = telegram_private_reminders.handle_telegram_private_reminder(
        tmp_path, own, history, 42, _DUE
    )
    if wrong:
        assert "暂无发送记录" in receipt
    else:
        assert "2026-12-07 16:20" in receipt
        assert ("已提醒" if scenario == "sent" else "未确认送达") in receipt
    assert "交报告" not in receipt
    for other in (key(bot_id=13), key(native_id="24"), key(storage_id=-2)):
        foreign = telegram_private_reminders.handle_telegram_private_reminder(
            tmp_path, other, history, 42, _DUE
        )
        assert "没有编号" in foreign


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["summary", "error", "tool_call", "revoked", "disabled", "rescheduled", "edited"],
)
async def test_approved_text_only_agent_wake_uses_qq_notice_and_fallback(  # noqa: C901, PLR0915
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent import private_organizer, private_scheduler
    from src.plugins.yawn_core.yawn_agent import telegram_private_reminders as reminders
    from src.plugins.yawn_core.yawn_agent.private_prompt import PRIVATE_SCHEDULED_NOTICE
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings

    _, key, _ = setup
    own = key()
    bot: Any = SimpleNamespace(self_id=str(own.bot_id))
    for flag in (
        "private_agent_proactive", "private_agent_enabled", "private_agent_auto_reply"
    ):
        monkeypatch.setattr(private_scheduler.private_agent_config, flag, True)
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)

    before = await reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, AsyncMock(return_value=False)
    )
    assert before == 0
    repeat = "每天" if case in {"rescheduled", "edited"} else "一次"
    reply = reminders.handle_telegram_private_reminder(
        tmp_path, own,
        f"/提醒 到点摘要 课程 | {repeat} 2026-12-07 16:20 | 课程改为周四。请带书。",
        12, _NOW,
    )
    assert "已安排到点摘要" in reply
    authorized = True

    async def current() -> bool:
        return authorized

    async def complete(
        messages: list[Any], tools: list[Any], *, tool_choice: str
    ) -> ChatCompletionMessage | None:
        nonlocal authorized
        assert tools == [] and tool_choice == "none"
        user_input = [x["content"] for x in messages if x["role"] == "user"]
        assert len(user_input) == 1
        assert PRIVATE_SCHEDULED_NOTICE in user_input[0]
        if case == "edited" and "课程改为周五" in user_input[0]:
            return ChatCompletionMessage(
                role="assistant", content="周五上课，记得带笔。"
            )
        assert "课程改为周四" in user_input[0]
        assert messages[-1]["role"] == "system"
        assert "本次仅概括 task" in messages[-1]["content"]
        if case == "error":
            raise OSError
        if case == "tool_call":
            return ChatCompletionMessage.model_validate({
                "role": "assistant", "content": "不应发送",
                "tool_calls": [{"id": "x", "type": "function", "function": {
                    "name": "toolbox", "arguments": "{}",
                }}],
            })
        if case == "revoked":
            authorized = False
        if case == "edited":
            changed = reminders.handle_telegram_private_reminder(
                tmp_path, own, "/提醒 改内容 1 | 课程改为周五。请带笔。", 13, _DUE
            )
            assert "时间和授权不变" in changed
        if case == "rescheduled":
            changed = reminders.handle_telegram_private_reminder(
                tmp_path, own, "/提醒 改期 1 | 每天 2026-12-07 17:00", 13, _DUE
            )
            assert "已改期" in changed
        return ChatCompletionMessage(role="assistant", content="周四上课，记得带书。")

    model = AsyncMock(side_effect=complete)
    wires = []

    async def send_native(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((message.target, message.text))
        return "902"

    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send_native
    )
    if case == "disabled":
        monkeypatch.setattr(reminders, "load_settings", lambda: ScheduleSettings(
            private_agent_mode=False
        ))
    suppressed = case in {"revoked", "rescheduled", "edited"}
    assert await reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, current, complete=model,
    ) == int(not suppressed)
    assert await reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, current, complete=model,
    ) == 0
    text = (
        "周四上课，记得带书。" if case == "summary"
        else "⏰ 到点了：课程改为周四。请带书。"
    )
    assert wires == ([] if suppressed else [(own.actor.user, text)])
    if case in {"rescheduled", "edited"}:
        record = reminders.read_telegram_private_record(
            tmp_path, own, reminders.TelegramPrivateRecord.REMINDERS
        )
        assert record is not None
        (item,) = record["reminders"]
        assert "last_result" not in item and item["mode"] == "agent"
        if case == "edited":
            assert item["due"] == "2026-12-08 16:20"
            assert item["content"] == "课程改为周五。请带笔。"
        else:
            assert item["due"] == "2026-12-07 17:00"
    assert model.await_count == int(case != "disabled")
    if case == "edited":
        assert await reminders.dispatch_telegram_private_reminders(
            tmp_path, own, bot, _DUE + timedelta(days=1), current, complete=model,
        ) == 1
        assert wires == [(own.actor.user, "周五上课，记得带笔。")]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["calculation", "reused", "blocked", "revoked"])
async def test_scheduled_toolbox_is_bound_to_the_exact_authorized_reminder(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    import json

    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent import private_organizer, private_scheduler
    from src.plugins.yawn_core.yawn_agent import telegram_private_reminders as reminders
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings

    _, key, _ = setup
    own = key()
    bot: Any = SimpleNamespace(self_id=str(own.bot_id))
    for flag in ("proactive", "enabled", "auto_reply"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    suffix = "换算 | 一次 2026-12-07 16:20 | 把 12 公里换算为米"
    if case == "reused":
        created = reminders.handle_telegram_private_reminder(
            tmp_path, own, f"/提醒 到点摘要 {suffix}", 10, _NOW,
        )
        assert "已安排到点摘要" in created
    created = reminders.handle_telegram_private_reminder(
        tmp_path, own, f"/提醒 到点用小工具箱 {suffix}", 11, _NOW,
    )
    assert ("已有同样的提醒" if case == "reused" else "不联网") in created

    enrolled = True
    wires = []

    async def current() -> bool:
        return enrolled

    async def send_native(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((message.target, message.text))
        return "903"

    async def complete(
        messages: list[Any], tools: list[Any], *, tool_choice: str
    ) -> ChatCompletionMessage:
        nonlocal enrolled
        if case == "reused":
            assert tools == [] and tool_choice == "none"
            return ChatCompletionMessage(role="assistant", content="原文摘要")
        offered = {tool["function"]["name"]: tool["function"] for tool in tools}
        assert set(offered) == {"open_tools", "use_tool"}
        leaves = offered["use_tool"]["parameters"]["properties"]["tool"]["enum"]
        assert leaves == ["toolbox"]
        assert "12 公里" in next(m["content"] for m in messages if m["role"] == "user")
        if messages[-1]["role"] == "tool":
            expected_meters = 12_000
            payload = json.loads(messages[-1]["content"])
            assert payload["ok"] and payload["result"]["result"] == expected_meters
            return ChatCompletionMessage(
                role="assistant", content="12 公里 = 12000 米。"
            )
        if case == "revoked":
            enrolled = False
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "run_code" if case == "blocked" else "use_tool",
                "arguments": json.dumps({
                    "tool": "toolbox", "args": {
                        "op": "convert", "value": 12, "from_unit": "km", "to_unit": "m",
                    },
                }),
            }}],
        })

    model = AsyncMock(side_effect=complete)
    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send_native
    )
    count = await reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, current, complete=model,
    )
    expected = {
        "calculation": "12 公里 = 12000 米。",
        "reused": "原文摘要",
        "blocked": "⏰ 到点了：把 12 公里换算为米",
    }
    assert count == int(case in expected)
    assert wires == ([(own.actor.user, expected[case])] if case in expected else [])
    assert model.await_count == (2 if case == "calculation" else 1)


def _scheduled_worker_toolbox_reply(
    messages: Any, tools: Any,
) -> Any:
    import json

    from openai.types.chat import ChatCompletionMessage

    assert [tool["function"]["name"] for tool in tools] == ["toolbox", "finish"]
    if messages[-1]["role"] == "tool":
        denied, actual = (json.loads(row["content"]) for row in messages[-2:])
        assert not denied["ok"]
        meters = 12_000
        assert actual["ok"] and actual["result"]["result"] == meters
        return ChatCompletionMessage(role="assistant", content="12000 米")
    return ChatCompletionMessage.model_validate({
        "role": "assistant",
        "tool_calls": [
            {"id": "deny", "type": "function", "function": {
                "name": "schedules", "arguments": '{"action":"add"}',
            }},
            {"id": "convert", "type": "function", "function": {
                "name": "toolbox", "arguments": json.dumps({
                    "op": "convert", "value": 12, "from_unit": "km", "to_unit": "m",
                }),
            }},
        ],
    })


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["success", "error", "quota", "disabled", "toolbox", "no_upgrade"]
)
async def test_scheduled_delegation_reuses_qq_worker_and_quota(  # noqa: PLR0915
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent import private_organizer, private_scheduler
    from src.plugins.yawn_core.yawn_agent import telegram_private_reminders as reminders
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        update_telegram_background_tasks,
    )

    _, key, _ = setup
    own = key()
    bot: Any = SimpleNamespace(self_id=str(own.bot_id))
    for flag in ("proactive", "enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True
        )
    monkeypatch.setattr(
        private_scheduler.private_agent_config, "private_agent_task_daily", 1
    )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    tasks = tmp_path / "tasks"
    scheduled = tmp_path / "reminders"
    tasks.mkdir()
    scheduled.mkdir()
    text = "把 12 公里换算为米" if case == "toolbox" else "把周四上课写成一句英文"
    base = f"/提醒 到点委派 课表 | 一次 2026-12-07 16:20 | {text}"
    with_tools = base.replace("到点委派", "到点委派[toolbox]")
    command = with_tools if case == "toolbox" else base
    invalid = base.replace("到点委派", "到点委派[schedules]")
    assert "用法" in reminders.handle_telegram_private_reminder(
        scheduled, own, invalid, 19, _NOW, worker_enabled=True
    )
    assert "未开启后台任务" in reminders.handle_telegram_private_reminder(
        scheduled, own, command, 20, _NOW
    )
    assert "已安排到点委派" in reminders.handle_telegram_private_reminder(
        scheduled, own, command, 20, _NOW, worker_enabled=True
    )
    if case == "no_upgrade":
        assert "已有同样的提醒" in reminders.handle_telegram_private_reminder(
            scheduled, own, with_tools, 21, _NOW, worker_enabled=True
        )
    if case == "quota":
        update_telegram_background_tasks(
            tasks, own, lambda row: row.update(
                flags={"task_day": "2026-12-07", "task_used": 1}
            ),
        )

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        if case == "toolbox":
            return _scheduled_worker_toolbox_reply(messages, tools)
        assert [tool["function"]["name"] for tool in tools] == ["finish"]
        assert "files" not in tools[0]["function"]["parameters"]["properties"]
        assert "把周四上课写成一句英文" in messages[1]["content"]
        if case == "error":
            raise OSError
        return ChatCompletionMessage(role="assistant", content="Class is on Thursday.")

    wires = []

    async def send_native(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((message.target, message.text))
        return "904"

    model = AsyncMock(side_effect=complete)
    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send_native
    )
    allowed = AsyncMock(return_value=True)
    def get_tasks() -> Path | None:
        return None if case == "disabled" else tasks

    assert await reminders.dispatch_telegram_private_reminders(
        scheduled, own, bot, _DUE, allowed, complete=model, tasks_root=get_tasks,
    ) == 1
    assert await reminders.dispatch_telegram_private_reminders(
        scheduled, own, bot, _DUE, allowed, complete=model, tasks_root=get_tasks,
    ) == 0
    assert model.await_count == (
        2 if case == "toolbox" else int(case in {"success", "error", "no_upgrade"})
    )
    expected = {
        "success": "Class is on Thursday.",
        "no_upgrade": "Class is on Thursday.",
        "toolbox": "12000 米",
    }.get(case, f"⏰ 到点了：{text}")
    assert wires == [(own.actor.user, expected)]
    receipt = reminders.handle_telegram_private_reminder(
        scheduled, own, "/提醒 历史 1", 22, _DUE
    )
    label = (
        "已替他办" if case in {"success", "no_upgrade", "toolbox"}
        else "没办成，改发了提醒"
    )
    assert label in receipt
    assert text not in receipt and expected not in receipt
    flags = update_telegram_background_tasks(tasks, own, dict).get("flags", {})
    assert flags.get("task_used", 0) == int(case != "disabled")


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", ["keep", "withdraw"])
async def test_crashing_agent_does_not_abandon_other_claimed_reminders(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revoke: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent import (
        private_organizer,
        private_scheduler,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_reminders as reminders,
    )
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings

    _, key, _ = setup
    own = key()
    bot: Any = SimpleNamespace(self_id=str(own.bot_id))
    guard = AsyncMock(return_value=True)
    for flag in ("proactive", "enabled", "auto_reply"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    first = "/提醒 到点摘要 课程 | 一次 2026-12-07 16:20 | 课程在周四"
    second = "/提醒 创建 图书 | 一次 2026-12-07 16:20 | 还书"
    assert "已安排到点摘要" in reminders.handle_telegram_private_reminder(
        tmp_path, own, first, 18, _NOW
    )
    assert "已设置提醒" in reminders.handle_telegram_private_reminder(
        tmp_path, own, second, 19, _NOW
    )

    async def broken_model(*_: Any, **_kwargs: Any) -> None:
        if revoke == "withdraw":
            guard.return_value = False
        msg = "provider returned an unexpected response"
        raise RuntimeError(msg)

    wires: list[str] = []

    async def send_native(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        assert message.target == own.actor.user
        wires.append(message.text)
        return "924"

    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send_native
    )
    model = AsyncMock(side_effect=broken_model)
    expected = ["⏰ 到点了：课程在周四", "⏰ 提醒：还书"] if revoke == "keep" else []
    assert await reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, guard, complete=model,
    ) == len(expected)
    assert await reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, guard, complete=model,
    ) == 0
    assert wires == expected
    model.assert_awaited_once()
    if revoke == "keep":
        for i, label in enumerate(("没办成，改发了提醒", "已提醒"), 1):
            assert label in reminders.handle_telegram_private_reminder(
                tmp_path, own, f"/提醒 历史 {i}", 20, _DUE
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "read", "no_upgrade", "disabled", "revoke_after_read", "revoke_before_send",
        "no_tool_call", "missing_agenda", "empty_agenda",
    ],
)
async def test_scheduled_worker_only_reads_the_approved_pending_todo_view(  # noqa: C901, PLR0915
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    import json
    from datetime import timezone

    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent import private_organizer, private_scheduler
    from src.plugins.yawn_core.yawn_agent import telegram_private_reminders as reminders
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        load_telegram_private_agenda,
        provision_telegram_private_agenda,
    )

    _, key, _ = setup
    own = key()
    bot: Any = SimpleNamespace(self_id=str(own.bot_id))
    for flag in ("proactive", "enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    tasks, scheduled, agenda = (tmp_path / name for name in ("tasks", "notify", "todo"))
    for directory in tasks, scheduled, agenda:
        directory.mkdir()
    due_at = datetime(2026, 12, 6, 16, 0, tzinfo=timezone.utc)
    source = (
        TelegramAgendaItem(1, "task", "撰写报告", due_at, done=False),
        TelegramAgendaItem(2, "task", "已完成的事项", None, done=True),
        TelegramAgendaItem(3, "reminder", "另一条提醒", due_at, done=False),
        *(TelegramAgendaItem(i, "task", f"待办 {i}", None, done=False)
          for i in range(4, 14)),
    )
    if case == "empty_agenda":
        source = ()
    if case != "missing_agenda":
        assert provision_telegram_private_agenda(agenda, own, source)
    for neighbor in (key(bot_id=13), key(native_id="24"), key(storage_id=-2)):
        foreign = (TelegramAgendaItem(1, "task", "别人的待办", None, done=False),)
        assert provision_telegram_private_agenda(agenda, neighbor, foreign)

    goal = "列出待办优先级"
    command = f"/提醒 到点委派[todos] 复盘 | 一次 2026-12-07 16:20 | {goal}"
    assert "未开启待办" in reminders.handle_telegram_private_reminder(
        scheduled, own, command, 19, _NOW, worker_enabled=True
    )
    create = partial(
        reminders.handle_telegram_private_reminder, scheduled, own,
        worker_enabled=True, agenda_enabled=True,
    )
    if case == "no_upgrade":
        assert "已安排到点委派" in create(command.replace("[todos]", ""), 20, _NOW)
        assert "已有同样的提醒" in create(command, 21, _NOW)
    else:
        assert "最多十条未完成的待办" in create(command, 20, _NOW)

    shown = reminders.list_telegram_private_reminders(scheduled, own)
    assert ("〔到点委派·只读待办〕" in shown) == (case != "no_upgrade")
    assert ("〔到点委派〕" in shown) == (case == "no_upgrade")
    assert "撰写报告" not in shown and "别人的待办" not in shown
    has_agenda = case != "disabled"
    summary = "优先撰写报告"
    reads = 0

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        nonlocal has_agenda, reads
        names = [tool["function"]["name"] for tool in tools]
        if case == "no_upgrade":
            assert names == ["finish"]
            return None
        assert names == ["todos", "finish"]
        params = tools[0]["function"]["parameters"]
        assert params["properties"] == {"action": {"type": "string", "enum": ["list"]}}
        assert "撰写报告" not in messages[1]["content"]
        if case == "no_tool_call":
            return ChatCompletionMessage(role="assistant", content="暂无待办")
        if messages[-1]["role"] == "tool":
            reads += 1
            denied, overreach, actual = (
                json.loads(row["content"]) for row in messages[-3:]
            )
            assert not denied["ok"] and not overreach["ok"]
            if case == "missing_agenda":
                assert not actual["ok"]
                return ChatCompletionMessage(role="assistant", content="暂无待办")
            view = actual["result"]
            if case == "empty_agenda":
                assert actual["ok"] and view == {"pending": 0}
                return ChatCompletionMessage(role="assistant", content="暂无待办")
            assert actual["ok"] and view["pending"] == len(source) - 2
            assert len(view["todos"]) == 10  # noqa: PLR2004 - fixed disclosure cap
            assert view["todos"][0] == {"content": "撰写报告", "due": "2026-12-07"}
            assert not {"已完成的事项", "另一条提醒", "别人的待办"} & {
                row["content"] for row in view["todos"]
            }
            if case == "revoke_after_read":
                has_agenda = False
            return ChatCompletionMessage(role="assistant", content=summary)
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": cid, "type": "function", "function": {
                    "name": "todos", "arguments": json.dumps(args),
                }}
                for cid, args in (
                    ("write", {"action": "delete", "id": 1}),
                    ("widen", {"action": "list", "include_done": True}),
                    ("read", {"action": "list"}),
                )
            ],
        })

    wires = []

    async def send(_self: Any, message: Any, *, before_attempt: Any) -> str:
        nonlocal has_agenda
        if case == "revoke_before_send":
            has_agenda = False
        if not await before_attempt():
            raise reminders.TelegramOutboundAuthorizationError
        wires.append((message.target, message.text))
        return "900"

    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send
    )
    tick = partial(
        reminders.dispatch_telegram_private_reminders,
        scheduled, own, bot, _DUE, AsyncMock(return_value=True),
        complete=complete, tasks_root=lambda: tasks,
        agenda_root=lambda: agenda if has_agenda else None,
    )
    assert await tick() == int(case != "revoke_before_send")
    assert await tick() == 0
    expected = {"read": summary, "empty_agenda": "暂无待办"}.get(
        case, f"⏰ 到点了：{goal}"
    )
    expected_wires = (
        [] if case == "revoke_before_send" else [(own.actor.user, expected)]
    )
    assert wires == expected_wires
    assert reads == int(case not in {"disabled", "no_upgrade", "no_tool_call"})
    if case == "missing_agenda":
        assert load_telegram_private_agenda(agenda, own) is None
    else:
        assert load_telegram_private_agenda(agenda, own) == source
    receipt = reminders.handle_telegram_private_reminder(
        scheduled, own, "/提醒 历史 1", 22, _DUE
    )
    label = {
        "read": "已替他办", "empty_agenda": "已替他办",
        "revoke_before_send": "未确认送达",
    }.get(case, "没办成，改发了提醒")
    assert label in receipt


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["combined", "no_upgrade", "invalid_grant"])
async def test_scheduled_worker_combines_only_the_exact_approved_tool_grant(
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    import json

    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent import private_organizer, private_scheduler
    from src.plugins.yawn_core.yawn_agent import telegram_private_reminders as reminders
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )

    _, key, _ = setup
    own = key()
    bot: Any = SimpleNamespace(self_id=str(own.bot_id))
    for flag in ("proactive", "enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    assert provision_telegram_private_agenda(
        tmp_path, own, (TelegramAgendaItem(1, "task", "跑步 3 公里", None, done=False),)
    )
    create = partial(
        reminders.handle_telegram_private_reminder, tmp_path, own,
        worker_enabled=True, agenda_enabled=True,
    )
    target = "把我的跑步待办中的公里数换算为米"
    both = f"/提醒 到点委派[todos,toolbox] 跑步 | 一次 2026-12-07 16:20 | {target}"
    assert "用法" in create(both.replace("toolbox", "schedules"), 18, _NOW)
    assert "用法" in create(both.replace("toolbox", "todos"), 19, _NOW)
    if mode == "no_upgrade":
        assert "已安排" in create(both.replace("todos,toolbox", "todos"), 20, _NOW)
        assert "已有同样的提醒" in create(both, 21, _NOW)
    else:
        assert "另开放小工具箱" in create(both, 20, _NOW)
    if mode == "invalid_grant":
        reminders.update_telegram_reminder_record(
            tmp_path, own, lambda record: record["reminders"][0].update(
                telegram_worker_tools=["todos", ["toolbox"]]
            ),
        )

    listing = reminders.list_telegram_private_reminders(tmp_path, own)
    label = {
        "combined": "只读待办·小工具箱",
        "no_upgrade": "只读待办",
        "invalid_grant": "授权无效",
    }[mode]
    assert f"〔到点委派·{label}〕" in listing
    summary = "跑步 3000 米"

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        names = [tool["function"]["name"] for tool in tools]
        expected = ["toolbox", "todos", "finish"] if mode == "combined" else [
            "todos", "finish"
        ]
        assert names == expected
        if messages[-1]["role"] == "tool":
            agenda, calc, disallowed = (
                json.loads(row["content"]) for row in messages[-3:]
            )
            assert agenda["result"]["todos"] == [{"content": "跑步 3 公里"}]
            assert not disallowed["ok"]
            if mode == "no_upgrade":
                assert not calc["ok"]
                return ChatCompletionMessage(role="assistant", content="跑步 3 公里")
            assert calc["ok"] and calc["result"]["result"] == 3000  # noqa: PLR2004
            return ChatCompletionMessage(role="assistant", content=summary)
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": cid, "type": "function", "function": {
                    "name": name, "arguments": json.dumps(args),
                }}
                for cid, name, args in (
                    ("list", "todos", {"action": "list"}),
                    ("convert", "toolbox", {
                        "op": "convert", "value": 3, "from_unit": "km", "to_unit": "m",
                    }),
                    ("denied", "schedules", {"action": "preview", "in_minutes": 15}),
                )
            ],
        })

    wires = []

    async def send(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((message.target, message.text))
        return "900"

    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send
    )
    model = AsyncMock(side_effect=complete)
    assert await reminders.dispatch_telegram_private_reminders(
        tmp_path, own, bot, _DUE, AsyncMock(return_value=True),
        complete=model, tasks_root=lambda: tmp_path, agenda_root=lambda: tmp_path,
    ) == 1
    expected_body = {
        "combined": summary, "no_upgrade": "跑步 3 公里",
        "invalid_grant": f"⏰ 到点了：{target}",
    }[mode]
    assert wires == [(own.actor.user, expected_body)]
    assert model.await_count == (0 if mode == "invalid_grant" else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "disabled", "revoked", "skipped"])
@pytest.mark.parametrize("tool", ["web_search", "web_fetch"])
async def test_due_worker_uses_only_the_owner_fixed_web_target(  # noqa: C901, PLR0915
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, tool: str,
) -> None:
    import json

    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent import private_organizer, private_scheduler
    from src.plugins.yawn_core.yawn_agent import telegram_private_reminders as reminders
    from src.plugins.yawn_core.yawn_agent import web_search_client as client
    from src.plugins.yawn_core.yawn_agent import web_search_policy as policy
    from src.plugins.yawn_core.yawn_agent.private_web_scope import (
        telegram_private_web_scope,
    )
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings

    _, key, _ = setup
    owner = key()
    bot: Any = SimpleNamespace(self_id=str(owner.bot_id))
    for flag in ("proactive", "enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True,
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    monkeypatch.setattr(policy, "STATE_DIR", tmp_path / "web")
    monkeypatch.setattr(client, "find_api_key", lambda: "offline")
    scheduled, tasks = tmp_path / "reminders", tmp_path / "tasks"
    scheduled.mkdir()
    tasks.mkdir()
    is_fetch = tool == "web_fetch"
    target = "https://example.com/notes" if is_fetch else "Python 3.10 官方发布说明"
    summary = "已查：发布说明"
    fetch_enabled = False
    monkeypatch.setattr(
        policy, "load_settings",
        lambda: policy.WebSearchSettings(fetch_enabled=fetch_enabled),
    )
    monkeypatch.setattr(reminders, "load_web_settings", policy.load_settings)
    command_prefix = f"/提醒 到点委派[{tool}] 版本 | 一次 2026-12-07 16:20 | "
    command = command_prefix + target
    assert "未获准联网" in reminders.handle_telegram_private_reminder(
        scheduled, owner, command, 10, _NOW, worker_enabled=True,
    )
    if is_fetch:
        assert "未获准联网" in reminders.handle_telegram_private_reminder(
            scheduled, owner, command, 10, _NOW, worker_enabled=True, web_enabled=True,
        )
        fetch_enabled = True
        for invalid in ("w1", "http://127.0.0.1/local", "https://name:pw@example.com"):
            assert "公开网址无效" in reminders.handle_telegram_private_reminder(
                scheduled, owner, command_prefix + invalid, 10, _NOW,
                worker_enabled=True, web_enabled=True,
            )
    accepted = reminders.handle_telegram_private_reminder(
        scheduled, owner, command, 10, _NOW, worker_enabled=True, web_enabled=True,
    )
    expected_scope = "只读所填公开网址首段" if is_fetch else "只按所填关键词搜索一次"
    assert expected_scope in accepted
    assert "不能直接改已授权" in reminders.handle_telegram_private_reminder(
        scheduled, owner, "/提醒 改内容 1 | https://example.org/other", 11, _NOW,
    )
    fetch_enabled = mode != "disabled"
    listing = reminders.list_telegram_private_reminders(scheduled, owner)
    assert ("到点委派·只读指定公开网页" if is_fetch else "到点委派·搜索") in listing

    daily = 0 if mode == "disabled" and not is_fetch else 1
    allowed = AsyncMock(return_value=True)

    def quota() -> int:
        return daily

    async def lookup(value: str, **_kw: Any) -> Any:
        nonlocal daily, fetch_enabled
        assert value == target
        if mode == "revoked":
            if is_fetch:
                fetch_enabled = False
            else:
                daily = 0
        if is_fetch:
            return client.FetchedPage(target, "正文标题", "离线摘要", 0)
        hits = (client.SearchHit("发布说明", "https://example.com/", "离线摘要"),)
        return client.SearchResponse(value, hits, 1, 0)

    provider = AsyncMock(side_effect=lookup)
    monkeypatch.setattr(client, "DeepSeekWebClient", lambda: SimpleNamespace(**{
        "fetch" if is_fetch else "search": provider,
    }))

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        assert [entry["function"]["name"] for entry in tools] == [tool, "finish"]
        params = tools[0]["function"]["parameters"]["properties"]
        field = "target" if is_fetch else "query"
        assert set(params) == {field} and params[field]["enum"] == [target]
        assert "https://example.org/other" not in str(messages[0])
        if mode == "skipped":
            return ChatCompletionMessage(role="assistant", content="编造的搜索结果")
        attempts = [{field: "https://example.org/other" if is_fetch else "模型改词"}]
        if is_fetch:
            attempts.append({field: target, "offset": 500})
        attempts.append({field: target})
        if messages[-1]["role"] == "tool":
            results = [json.loads(row["content"]) for row in messages[-len(attempts):]]
            assert all(not row["ok"] for row in results[:-1])
            assert results[-1]["ok"] and "离线摘要" in str(results[-1])
            return ChatCompletionMessage(role="assistant", content=summary)
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": f"read-{idx}", "type": "function", "function": {
                    "name": tool,
                    "arguments": json.dumps(args, ensure_ascii=False),
                }}
                for idx, args in enumerate(attempts)
            ],
        })

    wires = []

    async def send_native(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((message.target, message.text))
        return "904"

    model = AsyncMock(side_effect=complete)
    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send_native,
    )
    assert await reminders.dispatch_telegram_private_reminders(
        scheduled, owner, bot, _DUE, allowed, complete=model,
        tasks_root=lambda: tasks, web_daily=quota,
    ) == 1
    assert await reminders.dispatch_telegram_private_reminders(
        scheduled, owner, bot, _DUE, allowed, complete=model,
        tasks_root=lambda: tasks, web_daily=quota,
    ) == 0
    if mode in {"normal", "revoked"}:
        provider.assert_awaited_once()
        scope = telegram_private_web_scope(owner, 1, allowed)
        assert scope is not None
        ledger = json.loads(scope.ledger.read_text(encoding="utf-8"))
        assert ledger["flags"]["web_used"] == 1
    else:
        provider.assert_not_awaited()
    if mode == "disabled":
        model.assert_not_awaited()
    expected = summary if mode == "normal" else f"⏰ 到点了：{target}"
    assert wires == [(owner.actor.user, expected)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["normal", "disabled", "revoked_on_read", "revoked_on_model"],
)
async def test_due_worker_reads_only_owner_selected_inbox_text(  # noqa: PLR0915
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent import (
        private_computer,
        private_organizer,
        private_scheduler,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_reminders as reminders,
    )
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings

    _, key, _ = setup
    owner = key()
    bot: Any = SimpleNamespace(self_id=str(owner.bot_id))
    for flag in ("proactive", "enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True,
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    scheduled, tasks = tmp_path / "reminders", tmp_path / "tasks"
    scheduled.mkdir()
    tasks.mkdir()
    enabled = mode != "disabled"
    ref = "sandbox:inbox/记录.txt"
    command = f"/提醒 到点委派[computer_files] 摘要 | 一次 2026-12-07 16:20 | {ref}"
    assert "未开启工作区" in reminders.handle_telegram_private_reminder(
        scheduled, owner, command, 10, _NOW, worker_enabled=True,
    )
    assert "请指定本人收件箱" in reminders.handle_telegram_private_reminder(
        scheduled, owner, command.replace(ref, "sandbox:out/记录.txt"), 10, _NOW,
        worker_enabled=True, workspace_enabled=True,
    )
    assert "4000 字" in reminders.handle_telegram_private_reminder(
        scheduled, owner, command, 10, _NOW,
        worker_enabled=True, workspace_enabled=True,
    )
    assert "不能直接改已授权的附件" in reminders.handle_telegram_private_reminder(
        scheduled, owner, "/提醒 改内容 1 | sandbox:inbox/另一份.txt", 11, _NOW,
    )
    assert "只读指定附件" in reminders.list_telegram_private_reminders(scheduled, owner)

    async def read(name: str, path: str, *, max_bytes: int) -> Any:
        nonlocal enabled
        assert name == private_computer.telegram_inbox_scope(owner)
        assert path == "inbox/记录.txt" and max_bytes == 256 * 1024
        if mode == "revoked_on_read":
            enabled = False
        return ("附件原文\n" + "a" * 4000 + "不该看到").encode(), "text/plain", "text"

    reader = AsyncMock(side_effect=read)
    monkeypatch.setattr(private_computer, "_ensure_open", lambda: None)
    monkeypatch.setattr(
        private_computer, "computer_status", AsyncMock(return_value=(True, None)),
    )
    monkeypatch.setattr(
        private_computer, "SandboxClient", lambda: SimpleNamespace(read_file=reader),
    )

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        nonlocal enabled
        assert [tool["function"]["name"] for tool in tools] == ["finish"]
        assert "附件原文" in str(messages) and "不该看到" not in str(messages)
        if mode == "revoked_on_model":
            enabled = False
        return ChatCompletionMessage(role="assistant", content="已摘要")

    model = AsyncMock(side_effect=complete)
    wires = []

    async def send_native(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((message.target, message.text))
        return "905"

    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", send_native,
    )
    fire = partial(
        reminders.dispatch_telegram_private_reminders, scheduled, owner, bot,
        _DUE, AsyncMock(return_value=True), complete=model,
        tasks_root=lambda: tasks, workspace_enabled=lambda: enabled,
    )
    reader.assert_not_awaited()
    assert await fire() == 1
    assert await fire() == 0
    assert reader.await_count == int(mode != "disabled")
    assert model.await_count == int(mode in {"normal", "revoked_on_model"})
    expected = (
        "仅依据文件前 4000 字：\n已摘要" if mode == "normal" else f"⏰ 到点了：{ref}"
    )
    assert wires == [(owner.actor.user, expected)]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["sent", "revoked", "unknown"])
async def test_scheduled_file_kit_shares_qq_quota_and_sends_only_original_dm(  # noqa: PLR0915
    setup: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from hashlib import sha256

    from src.plugins.yawn_core.yawn_agent import (
        private_organizer,
        private_scheduler,
    )
    from src.plugins.yawn_core.yawn_agent import telegram_private_artifacts as artifacts
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_background_tasks as tasks,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_reminders as reminders,
    )
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        update_telegram_background_tasks,
    )

    _, key, _ = setup
    owner = key()
    bot: Any = SimpleNamespace(self_id=str(owner.bot_id))
    for flag in ("proactive", "enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(
            private_scheduler.private_agent_config, f"private_agent_{flag}", True,
        )
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "load_settings", ScheduleSettings)
    scheduled, task_root = tmp_path / "reminders", tmp_path / "tasks"
    scheduled.mkdir()
    task_root.mkdir()
    content = '{"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/a.csv"}}'
    command = f"/提醒 到点委派[computer_do] 报表 | 一次 2026-12-07 16:20 | {content}"
    create = partial(reminders.handle_telegram_private_reminder, scheduled, owner)
    assert "需要获准" in create(command, 10, _NOW, worker_enabled=True)
    assert "只发回本人私聊" in create(
        command, 10, _NOW, worker_enabled=True, workspace_enabled=True,
        computer_enabled=True,
    )
    assert "不能直接改" in create("/提醒 改内容 1 | 其它文件", 11, _NOW)

    enabled = True
    data = b"xlsx-result"
    name = "background-0123456789abcdef.xlsx"
    ref = f"sandbox:out/{name}"

    async def execute(kit: dict[str, Any]) -> dict[str, Any]:
        nonlocal enabled
        assert kit["args"]["path"] == "sandbox:inbox/a.csv"
        if mode == "revoked":
            enabled = False
        return {"artifact": {
            "ref": ref, "size": len(data), "kind": "other",
            "digest": sha256(data).hexdigest(),
        }}

    worker = AsyncMock(side_effect=execute)
    monkeypatch.setattr(tasks.DateTaskInbox, "_execute_file_kit", worker)
    monkeypatch.setattr(
        artifacts, "_read_workspace_for_send",
        AsyncMock(return_value=(data, "other", name)),
    )
    sends = []

    async def media(plan: Any, payloads: Any, *, before_attempt: Any) -> Any:
        assert await before_attempt()
        assert plan.target == owner.actor.user and payloads == (data,)
        sends.append(plan)
        if mode == "unknown":
            raise OSError
        return ("92",)

    monkeypatch.setattr(
        artifacts, "TelegramMediaOutbound",
        lambda _bot: SimpleNamespace(send_media=media),
    )
    notices = []

    async def text(_self: Any, message: Any, *, before_attempt: Any) -> str:
        assert await before_attempt() and message.target == owner.actor.user
        notices.append(message.text)
        return "93"

    monkeypatch.setattr(
        reminders.TelegramTextOutbound, "send_guarded_private_text", text,
    )
    run = partial(
        reminders.dispatch_telegram_private_reminders, scheduled, owner, bot, _DUE,
        AsyncMock(return_value=True), tasks_root=lambda: task_root,
        workspace_enabled=lambda: True, computer_enabled=lambda: enabled,
    )
    assert await run() == int(mode != "unknown")
    assert await run() == 0
    worker.assert_awaited_once()
    record = update_telegram_background_tasks(task_root, owner, dict)
    assert record["flags"]["task_used"] == 1
    assert len(sends) == int(mode != "revoked")
    assert notices == (["这次定时文件任务未能交付附件。"] if mode == "revoked" else [])
    status = create("/提醒 历史 1", 12, _DUE)
    assert ("未确认送达" in status) is (mode == "unknown")
    assert "sandbox:" not in status
