"""Exercise NoneBot dispatcher registration with no live bot or model."""

from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import (
    _NOW,
    _STORAGE_ID,
    chat,
    pilot,
    platform,
    runtime,
)
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_explicit_pilot_handles_real_dispatch_and_keeps_legacy_routes(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_pilot_gate import (
        TelegramPrivatePilotSettings,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(chat.core, "_client", None)
    monkeypatch.setattr(chat.core, "_get_client", lambda *_args: None)
    event = Event.parse_event(_update("第一轮"))
    bot_user = (bot.self_id, event.get_user_id())
    calls = []

    async def complete(messages: Any, *_args: Any, **_kwargs: Any) -> Any:
        calls.append([entry for entry in messages if entry["role"] != "system"])
        return ChatCompletionMessage(role="assistant", content="试点回复")

    def snapshot() -> TelegramPrivatePilotSettings:
        return TelegramPrivatePilotSettings(
            pilot_enabled=active,
            private_agent_enabled=True,
            private_agent_auto_reply=True,
            allowed_bot_users=frozenset({bot_user}),
        )

    active = False
    await bot.handle_event(event)
    assert not sent and not calls
    matcher = register_private_text_pilot(
        build(complete, settings=snapshot), clock=lambda: _NOW
    )
    try:
        await bot.handle_event(event)
        assert not sent and not calls
        active = True
        await bot.handle_event(
            Event.parse_event(_update("不接群消息", chat_type="supergroup"))
        )
        assert not sent and not calls
        await bot.handle_event(Event.parse_event(_update("/对话")))
        assert "已进入" in sent[-1]["text"]
        await bot.handle_event(event)
        assert "AI 服务尚未配置" in sent[-1]["text"] and not calls
        await bot.handle_event(Event.parse_event(_update("/退出")))
        assert "已退出" in sent[-1]["text"]
        await bot.handle_event(event)
        await bot.handle_event(Event.parse_event(_update("第二轮")))
        assert len(calls) == 2  # noqa: PLR2004
        assert calls[0] == [{"role": "user", "content": "第一轮"}]
        assert calls[1] == [
            {"role": "user", "content": "第一轮"},
            {"role": "assistant", "content": "试点回复"},
            {"role": "user", "content": "第二轮"},
        ]
        assert [row["text"] for row in sent[-2:]] == ["试点回复", "试点回复"]
        assert sent[-1]["time"] > sent[-2]["time"]
        active = False
        await bot.handle_event(event)
        assert len(calls) == 2  # noqa: PLR2004
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_shared_private_switches_gate_pilot_with_explicit_guest_policy(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.telegram_private_pilot_gate import (
        TelegramPrivatePilotEnrollment,
        TelegramPrivatePilotSettings,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(chat.core, "_get_client", lambda *_args: None)
    event = Event.parse_event(_update("试点消息"))
    known = frozenset(
        {TelegramPrivatePilotEnrollment(bot.self_id, event.get_user_id(), _STORAGE_ID)}
    )
    pilot_enabled = False
    admitted = False
    completions = []

    async def complete(messages: Any, *_args: Any, **_kwargs: Any) -> Any:
        completions.append(messages)
        return ChatCompletionMessage(role="assistant", content="仅同一 Telegram 私聊")

    async def guest_allowed(_actor: Any) -> bool:
        return admitted

    def snapshot() -> TelegramPrivatePilotSettings:
        return TelegramPrivatePilotSettings.from_enrollment(
            known, pilot_enabled=pilot_enabled
        )

    matcher = register_private_text_pilot(
        build(complete, guest_allowed=guest_allowed, settings=snapshot),
        clock=lambda: _NOW,
    )
    try:
        monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
        monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
        await bot.handle_event(event)
        assert not sent and not completions

        pilot_enabled = True
        await bot.handle_event(event)
        assert not sent and not completions

        admitted = True
        monkeypatch.setattr(private_agent_config, "private_agent_enabled", False)
        await bot.handle_event(event)
        assert not sent and not completions

        monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
        monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", False)
        await bot.handle_event(event)
        assert not sent and not completions

        monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
        await bot.handle_event(event)
        assert sent[-1]["text"] == "仅同一 Telegram 私聊"
        assert len(completions) == 1

        admitted = False
        await bot.handle_event(event)
        assert len(completions) == len(sent) == 1
        await bot.handle_event(Event.parse_event(_update("/对话")))
        assert "已进入" in sent[-1]["text"]
    finally:
        matcher.destroy()
