"""Offline pilot integration using SDK events, SQLite and synthetic HTTP."""

import json
from datetime import datetime, timezone
from typing import Any

import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from test_telegram_ai_chat import chat
from test_telegram_private_transport import TELEGRAM_ID, _update
from test_telegram_text_pacer_integration import _bot, platform, runtime

__all__ = ["chat", "platform", "runtime"]

_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
_STORAGE_ID = -170


@pytest.fixture
def pilot(chat: Any, runtime: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from src.plugins.yawn_core.yawn_agent.private_tools import available_tools
    from src.plugins.yawn_core.yawn_agent.telegram_private_agent_identity import (
        resolve_telegram_private_agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_text_pilot import (
        TelegramPrivateTextPilot,
    )

    adapter, clock = runtime
    bot = _bot(adapter, "12")
    sent: list[dict[str, Any]] = []

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage") and isinstance(setup.json, dict)
        assert setup.json["chat_id"] == str(TELEGRAM_ID)
        sent.append({**setup.json, "time": clock.now})
        reply = {
            "message_id": len(sent),
            "date": 1,
            "chat": {"id": TELEGRAM_ID, "type": "private"},
        }
        return Response(200, content=json.dumps({"ok": True, "result": reply}))

    monkeypatch.setattr(type(adapter), "request", request)

    async def authorize(event: Any) -> Any:
        async with chat.factory() as db:
            return await resolve_telegram_private_agent_identity(event, db)

    async def enable() -> None:
        async with chat.factory() as db:
            db.add(
                chat.user(
                    user_id=_STORAGE_ID,
                    platform_id=str(TELEGRAM_ID),
                    platform="telegram",
                )
            )
            await db.commit()

    def build(complete: Any) -> Any:
        return TelegramPrivateTextPilot(
            authorize=authorize,
            complete=complete,
            tools=available_tools(computer=False),
        )

    return build, enable, sent, bot


@pytest.mark.asyncio
async def test_mapped_private_turn_calls_tool_then_sends_and_remembers(
    pilot: Any,
) -> None:
    build, enable, sent, bot = pilot
    calls = []

    async def complete(messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        calls.append(messages)
        assert tool_choice == "auto"
        if len(calls) == 1:
            assert messages == [{"role": "user", "content": "计算 2+3"}]
            return ChatCompletionMessage(
                role="assistant",
                tool_calls=[
                    {
                        "id": "calc",
                        "type": "function",
                        "function": {
                            "name": "use_tool",
                            "arguments": json.dumps(
                                {
                                    "tool": "toolbox",
                                    "args": {"op": "calc", "expression": "2+3"},
                                }
                            ),
                        },
                    }
                ],
            )
        if messages[-1]["role"] == "tool":
            assert json.loads(messages[-1]["content"])["result"] == 5  # noqa: PLR2004
            return ChatCompletionMessage(role="assistant", content="# 答案 5")
        assert messages[:-1] == [
            {"role": "user", "content": "计算 2+3"},
            {"role": "assistant", "content": "# 答案 5"},
        ]
        return ChatCompletionMessage(role="assistant", content="仍是 5。")

    runner = build(complete)
    event = Event.parse_event(_update("计算 2+3"))
    assert await runner.handle(bot, event, now=_NOW) is None
    assert not calls and not sent  # Same-number QQ row is not enough.
    await enable()
    assert await runner.handle(bot, event, now=_NOW) == ("1",)
    followup = Event.parse_event(_update("刚才是多少？"))
    assert await runner.handle(bot, followup, now=_NOW) == ("2",)
    assert sent[0]["text"] == "<b>答案 5</b>" and sent[0]["parse_mode"] == "HTML"
    assert sent[1]["time"] > sent[0]["time"]


@pytest.mark.asyncio
async def test_failed_model_notice_is_plain_and_commands_are_untouched(
    pilot: Any,
) -> None:
    build, enable, sent, bot = pilot
    await enable()
    runner = build(None)
    for update in (
        _update("/对话"),
        _update("hello", chat_type="group"),
        _update(text=None),
    ):
        assert await runner.handle(bot, Event.parse_event(update), now=_NOW) is None
    assert not sent
    event = Event.parse_event(_update("你好"))
    assert await runner.handle(bot, event, now=_NOW) == ("1",)
    assert "暂时不可用" in sent[0]["text"] and "parse_mode" not in sent[0]


@pytest.mark.asyncio
async def test_revocation_mid_turn_prevents_sending(pilot: Any, chat: Any) -> None:
    build, enable, sent, bot = pilot
    await enable()

    async def complete(_messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        assert tool_choice == "auto"
        async with chat.factory() as db:
            db.add(chat.feature(user_id=_STORAGE_ID, feature="ai_chat", enabled=False))
            await db.commit()
        return ChatCompletionMessage(role="assistant", content="不应送达")

    assert (
        await build(complete).handle(bot, Event.parse_event(_update("hi")), now=_NOW)
        is None
    )
    assert not sent
