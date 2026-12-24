"""Offline checks for revocation between model output and tool execution."""

import json
from datetime import datetime, timezone
from typing import Any

import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import chat, pilot, platform, runtime
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]

_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_revoked_guest_cannot_run_tool_or_send_followup_to_model(
    pilot: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        text_turn as turn,
    )

    build, enable, sent, bot = pilot
    await enable()
    consent = True
    calls: list[Any] = []

    async def guest_allowed(_actor: Any) -> bool:
        return consent

    def unexpected_tool(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("revoked Telegram pilot dispatched a tool")

    monkeypatch.setattr(turn, "execute_private_tool", unexpected_tool)

    async def complete(messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        nonlocal consent
        assert tool_choice == "auto"
        calls.append(messages)
        if (
            next(m["content"] for m in reversed(messages) if m["role"] == "user")
            != "申请工具"
        ):
            return ChatCompletionMessage(role="assistant", content="已收到。")
        consent = False
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "catalog",
                        "type": "function",
                        "function": {
                            "name": "open_tools",
                            "arguments": json.dumps({"tool": "toolbox"}),
                        },
                    }
                ],
            }
        )

    runner = build(complete, guest_allowed=guest_allowed)
    assert await runner.handle(
        bot, Event.parse_event(_update("先前内容")), now=_NOW
    ) == ("1",)
    assert (
        await runner.handle(bot, Event.parse_event(_update("申请工具")), now=_NOW)
        is None
    )
    assert [
        next(m["content"] for m in reversed(request) if m["role"] == "user")
        for request in calls
    ] == ["先前内容", "申请工具"]
    assert len(sent) == 1

    consent = True
    assert await runner.handle(
        bot, Event.parse_event(_update("恢复后的内容")), now=_NOW
    ) == ("2",)
    assert [m for m in calls[-1] if m["role"] != "system"] == [
        {"role": "user", "content": "恢复后的内容"}
    ]
