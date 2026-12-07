"""Typical provider SDK failures become safe notices, not dropped turns."""

import asyncio
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest
from nonebot.adapters.telegram.event import Event
from openai import APIConnectionError, APITimeoutError, AuthenticationError
from test_telegram_private_text_pilot import chat, pilot, platform, runtime
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]
_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "notice"),
    [
        ("authentication", "私聊 Agent 暂时不可用。"),
        ("connection", "私聊 Agent 暂时不可用。"),
        ("timeout", "私聊 Agent 回复超时，请稍后再试。"),
    ],
)
async def test_provider_sdk_failures_send_only_a_plain_notice(
    pilot: Any, failure: str, notice: str
) -> None:
    build, enable, sent, bot = pilot
    await enable()
    request = httpx.Request("POST", "https://provider.invalid/private")
    details = "private upstream details"
    errors = {
        "authentication": AuthenticationError(
            details,
            response=httpx.Response(401, request=request),
            body={"detail": details},
        ),
        "connection": APIConnectionError(message=details, request=request),
        "timeout": APITimeoutError(request=request),
    }

    async def complete(_messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        assert tool_choice == "auto"
        raise errors[failure]

    event = Event.parse_event(_update("一条消息"))
    assert await build(complete).handle(bot, event, now=_NOW) == ("1",)
    assert len(sent) == 1
    assert sent[0]["text"] == (
        f"{notice} 请回复你在本私聊里发送的原始纯文字消息，并发送 /重试。"
    )
    assert "parse_mode" not in sent[0]


@pytest.mark.asyncio
async def test_provider_cancellation_is_not_turned_into_a_reply(pilot: Any) -> None:
    build, enable, sent, bot = pilot
    await enable()

    async def complete(_messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        assert tool_choice == "auto"
        raise asyncio.CancelledError

    event = Event.parse_event(_update("取消该轮"))
    with pytest.raises(asyncio.CancelledError):
        await build(complete).handle(bot, event, now=_NOW)
    assert not sent
