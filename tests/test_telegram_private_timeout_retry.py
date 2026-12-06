"""Offline acceptance of timeout notices and manual retry on the private route."""

import asyncio
from itertools import pairwise
from typing import Any

import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import _NOW, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_timeout_sends_one_plain_notice_and_manual_retry_remains_usable(
    pilot: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent import telegram_private_text_turn as turn
    from src.plugins.yawn_telegram_ai_chat import try_private_text_pilot

    build, enable, sent, bot = pilot
    await enable()
    blocked = asyncio.Event()
    cancelled = asyncio.Event()
    calls: list[list[dict[str, Any]]] = []
    message = "请再试一次计算"
    reply = "这次回复成功。"
    followup = "刚才怎样？"

    async def complete(messages: list[dict[str, Any]], *_args: Any, **_kw: Any) -> Any:
        calls.append(messages)
        if len(calls) == 1:
            try:
                await blocked.wait()
            finally:
                cancelled.set()
        return ChatCompletionMessage(role="assistant", content=reply)

    runner = build(complete)

    async def deliver(content: str) -> tuple[str, ...] | None:
        event = Event.parse_event(_update(content))
        return await try_private_text_pilot(bot, event, pilot=runner, now=_NOW)

    with monkeypatch.context() as patch:
        patch.setattr(turn, "_TIMEOUT", 0.05)
        assert await deliver(message) == ("1",)
    assert cancelled.is_set()
    assert calls == [[{"role": "user", "content": message}]]
    assert [item["text"] for item in sent] == ["私聊 Agent 回复超时，请稍后再试。"]
    assert "parse_mode" not in sent[0]

    assert await deliver(message) == ("2",)
    assert await deliver(followup) == ("3",)
    assert calls == [
        [{"role": "user", "content": message}],
        [{"role": "user", "content": message}],
        [
            {"role": "user", "content": message},
            {"role": "assistant", "content": reply},
            {"role": "user", "content": followup},
        ],
    ]
    assert [item["text"] for item in sent[1:]] == [reply, reply]
    assert all(a["time"] < b["time"] for a, b in pairwise(sent))
