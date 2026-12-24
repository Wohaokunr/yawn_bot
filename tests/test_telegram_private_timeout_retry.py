"""Offline acceptance of timeout notices and manual retry on the private route."""

import asyncio
from itertools import pairwise
from typing import Any

import nonebot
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
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        text_turn as turn,
    )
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
        calls.append([entry for entry in messages if entry["role"] != "system"])
        if len(calls) == 1:
            try:
                await blocked.wait()
            finally:
                cancelled.set()
        return ChatCompletionMessage(role="assistant", content=reply)

    runner = build(complete)

    async def deliver(
        content: str, *, original: dict[str, Any] | None = None
    ) -> tuple[str, ...] | None:
        update = _update(content)
        update["message"]["message_id"] = 30
        if original is not None:
            update["message"]["reply_to_message"] = original
        event = Event.parse_event(update)
        return await try_private_text_pilot(bot, event, pilot=runner, now=_NOW)

    with monkeypatch.context() as patch:
        patch.setattr(turn, "_TIMEOUT", 0.05)
        assert await deliver(message) == ("1",)
    assert cancelled.is_set()
    assert calls == [[{"role": "user", "content": message}]]
    assert len(sent) == 1
    assert "私聊 Agent 回复超时" in sent[0]["text"]
    assert "/重试" in sent[0]["text"]
    assert "parse_mode" not in sent[0]

    assert await deliver("/重试", original=_update(message)["message"]) == ("2",)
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


@pytest.mark.asyncio
async def test_dispatcher_retries_only_own_plain_text(  # noqa: PLR0915 - ordered outage and recovery
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_telegram_private_text_pilot import _STORAGE_ID

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    source = "不用重新输入的原文"
    original = _update(source)
    user_id = original["message"]["from"]["id"]
    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"{bot.self_id}:{user_id}:{_STORAGE_ID}",
    }
    real_complete = boot._complete
    calls = []
    provider_ready = False
    monkeypatch.setattr(boot.llm, "get_client", lambda _provider: None)

    async def complete(messages: Any, tools: Any, *, tool_choice: str) -> Any:
        calls.append([entry for entry in messages if entry["role"] != "system"])
        if not provider_ready:
            return await real_complete(messages, tools, tool_choice=tool_choice)
        return ChatCompletionMessage(role="assistant", content="已恢复")

    async def retry(quoted: dict[str, Any] | None) -> None:
        update = _update("/重试")
        update["message"]["message_id"] = 20
        if quoted is not None:
            update["message"]["reply_to_message"] = quoted
        await bot.handle_event(Event.parse_event(update))

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    try:
        await bot.handle_event(Event.parse_event(_update(source)))
        assert "暂时不可用" in sent[-1]["text"]
        assert "/重试" in sent[-1]["text"]
        assert len(calls) == 1

        provider_ready = True
        wrong_sender = _update("另一位用户的内容")["message"]
        wrong_sender["from"]["id"] = user_id + 1
        wrong_chat = _update("另一私聊的内容")["message"]
        wrong_chat["chat"]["id"] = user_id + 1
        bot_reply = _update("Bot 的回复")["message"]
        bot_reply["from"]["is_bot"] = True
        newer = _update("尚未发送的引用")["message"]
        newer["message_id"] = 21
        for invalid in (
            None,
            wrong_sender,
            wrong_chat,
            bot_reply,
            newer,
            _update("/记住 不能把本地记忆命令送给模型")["message"],
            _update(None)["message"],
            _update("长" * 4097)["message"],
            _update(source, chat_type="group")["message"],
        ):
            await retry(invalid)
            assert "原始纯文字消息" in sent[-1]["text"]
        assert len(calls) == 1

        await retry(_update(source)["message"])
        assert sent[-1]["text"] == "已恢复"
        assert calls == [[{"role": "user", "content": source}]] * 2
        assert all(item["chat_id"] == str(user_id) for item in sent)

        sent_before = len(sent)
        config[enrollment] = ""
        await retry(_update(source)["message"])
        assert len(sent) == sent_before
        assert calls == [[{"role": "user", "content": source}]] * 2
    finally:
        matcher.destroy()
