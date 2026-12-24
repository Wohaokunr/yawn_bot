"""A configured Telegram matcher uses only the original schedule preview."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, Mock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]


def _call(call_id: str, name: str, args: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def _schedule(call_id: str, action: str, **args: object) -> dict[str, object]:
    return _call(
        call_id, "use_tool", {"tool": "schedules", "args": {"action": action, **args}}
    )


@pytest.mark.asyncio
async def test_configured_matcher_only_previews_through_original_schedules(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        text_pilot as telegram_private_text_pilot,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule as private_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        schedule_tool as private_schedule_tool,
    )
    from src.plugins.yawn_core.yawn_agent.schedule import policy as schedule_policy
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enroll, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enroll()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    now = datetime(2026, 12, 7, 23, 50, tzinfo=timezone.utc)
    monkeypatch.setattr(boot, "_utc_now", lambda: now)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(
        private_agent_config, "private_agent_tool_disclosure", "progressive"
    )
    monkeypatch.setattr(
        private_organizer, "_schedule_settings", schedule_policy.ScheduleSettings
    )
    no_state = Mock(
        side_effect=AssertionError("preview reached personal data or dispatch")
    )
    for target, name in (
        (private_organizer.store, "load"),
        (private_organizer.store, "update"),
        (private_organizer, "add_reminder"),
        (private_schedule, "collect_due"),
        (private_schedule, "finish"),
        (private_schedule_tool, "_list"),
    ):
        monkeypatch.setattr(target, name, no_state)

    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
    }
    revoke = False
    original = telegram_private_text_pilot.scoped_schedule_preview
    scope_calls = []

    async def observed(*args: Any, **kwargs: Any) -> dict[str, Any]:
        scope_calls.append(args[0])
        if revoke:
            # After the batch check, before per-tool authorization.
            config[enrollment] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
        return await original(*args, **kwargs)

    monkeypatch.setattr(
        telegram_private_text_pilot, "scoped_schedule_preview", observed
    )
    results: list[list[dict[str, Any]]] = []

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        if messages[-1]["role"] == "tool":
            results.append(
                [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            )
            return ChatCompletionMessage(
                role="assistant", content="只预览，未设置提醒。"
            )
        visible = next(
            tool["function"]["parameters"]["properties"]["tool"]["enum"]
            for tool in tools
            if tool["function"]["name"] == "use_tool"
        )
        assert "schedules" in visible
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    _call("dir", "open_tools", {"family": "time"}),
                    _schedule("preview", "preview", in_minutes=20),
                    _schedule("write", "add", in_minutes=20, content="不得保存"),
                    _schedule("private-list", "list"),
                ],
            }
        )

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    event = Event.parse_event(_update("预览 20 分钟后的提醒时间"))
    try:
        await bot.handle_event(event)
        assert [item["text"] for item in sent] == ["只预览，未设置提醒。"]
        revoke = True
        await bot.handle_event(event)
        await bot.handle_event(event)
        assert len(sent) == 1  # Only the initial synthetic reply.
    finally:
        matcher.destroy()

    assert len(scope_calls) == 2  # noqa: PLR2004 - one granted, one revoked
    assert all(scope.actor.storage_user_id == _STORAGE_ID for scope in scope_calls)
    granted, denied = results
    (leaf,) = granted[0]["result"]["tools"]
    assert leaf["tool"] == "schedules" and "action*: preview" in leaf["args"]
    assert not any(
        field in leaf["args"] for field in ("group:", "content:", "ref:", "mode:")
    )
    result = granted[1]["result"]
    assert result["preview"] and result["first"] == "2026-12-08 08:10"
    assert result["timezone"] == "Asia/Shanghai" and "不会发送" in result["note"]
    assert "done" not in result and "ref" not in result
    assert {granted[2]["error_code"], granted[3]["error_code"]} == {"invalid_args"}
    assert denied[1]["error_code"] == "permission"
    no_state.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_from_owner_draft_through_wake_and_receipt(  # noqa: PLR0915 - one end-to-end contract
    pilot: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_telegram_private_reminder_create import _event
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import reminders
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "_scheduled_agent_enabled", lambda: True)
    now = datetime(2026, 12, 7, 23, 50, tzinfo=timezone.utc)
    action = "add"

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        if messages[-1]["role"] == "tool":
            denied, preview = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            assert not denied["ok"] and not preview["result"]["saved"]
            return ChatCompletionMessage(role="assistant", content="伪称已经修改成功。")
        assert any(
            t["function"]["name"] == "use_tool"
            and "schedules" in t["function"]["parameters"]["properties"]["tool"]["enum"]
            for t in tools
        )
        fields = {
            "add": {"content": "总结本周计划", "in_minutes": 20},
            "edit": {"ref": "p1", "in_minutes": 30},
            "history": {"ref": "p1"},
            "list": {},
            "cancel": {"ref": "p1"},
            "pause": {"ref": "p1"},
            "resume": {"ref": "p1"},
        }[action]
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                _schedule("forged", "confirm", confirm_id="abc"),
                _schedule("proposal", action, **fields),
            ],
        })

    enabled = build(complete, reminders_root=lambda: tmp_path)
    matcher = register_private_text_pilot(enabled, clock=lambda: now)
    try:
        for mid, verb, clock in [(90, "创建", "08:10"), (92, "修改", "08:20")]:
            action = "add" if verb == "创建" else "edit"
            request = f"拟定时 Agent：{verb}一个总结本周计划的定时 Agent"
            await bot.handle_event(_event(request, mid))
            assert "尚未保存" in sent[-1]["text"] and clock in sent[-1]["text"]
            assert "伪称" not in sent[-1]["text"]
            command = sent[-1]["text"].splitlines()[-1]
            unchanged = sorted(p.read_bytes() for p in tmp_path.rglob("*.json"))
            if action == "add":
                assert unchanged == []
            else:
                assert b"2026-12-08 08:10" in unchanged[0]
            await bot.handle_event(_event(command, mid + 1))
            assert f"已{'安排' if action == 'add' else '修改'}" in sent[-1]["text"]
            assert clock in sent[-1]["text"]

        action = "list"
        await bot.handle_event(_event("管理定时 Agent：列出当前任务", 94))
        assert "p1" in sent[-1]["text"] and "08:20" in sent[-1]["text"]
        for mid, operation, verb in [(95, "cancel", "取消"), (96, "pause", "暂停")]:
            action = operation
            await bot.handle_event(_event(f"管理定时 Agent：{verb} p1", mid))
            assert f"尚未保存：{verb} p1" in sent[-1]["text"]
        await bot.handle_event(_event(sent[-1]["text"].splitlines()[-1], 97))
        assert "已暂停" in sent[-1]["text"]
        action = "resume"
        await bot.handle_event(_event("管理定时 Agent：恢复 p1", 98))
        await bot.handle_event(_event(sent[-1]["text"].splitlines()[-1], 99))
        assert "已恢复" in sent[-1]["text"]

        scope = _scope(bot.self_id)
        allow = AsyncMock(return_value=True)
        scheduled = AsyncMock(return_value=ChatCompletionMessage(
            role="assistant", content="本周计划摘要。",
        ))

        async def tick(clock: str) -> int:
            return await reminders.dispatch_telegram_private_reminders(
                tmp_path, scope, bot, datetime.fromisoformat(clock), allow,
                complete=scheduled,
            )

        assert await tick("2026-12-08 08:10") == 0
        assert await tick("2026-12-08 08:20") == 1
        assert sent[-1]["text"] == "本周计划摘要。"
        assert await tick("2026-12-08 08:20") == 0
        scheduled.assert_awaited_once()
        action = "history"
        await bot.handle_event(_event("管理定时 Agent：查看 p1 回执", 100))
        assert "08:20" in sent[-1]["text"] and "已替他办" in sent[-1]["text"]
        assert "本周计划摘要" not in sent[-1]["text"]
    finally:
        matcher.destroy()
