"""A configured Telegram matcher uses only the original schedule preview."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import Mock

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
    from src.plugins.yawn_core.yawn_agent import (
        private_organizer,
        private_schedule,
        private_schedule_tool,
        schedule_policy,
        telegram_private_text_pilot,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_pilot_bootstrap as boot,
    )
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
