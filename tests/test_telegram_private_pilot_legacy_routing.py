"""Use the registered legacy path and an explicit offline pilot on the same bot."""

from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_ai_chat import chat
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat"]
_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_active_legacy_route_owns_turns_until_exit_or_pilot_is_explicit(
    chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.pilot_gate import (
        TelegramPrivatePilotSettings,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.text_pilot import (
        build_telegram_private_text_pilot,
    )
    from src.plugins.yawn_telegram_ai_chat import try_private_text_pilot

    bot = chat.bot
    settings = TelegramPrivatePilotSettings(
        pilot_enabled=True,
        private_agent_enabled=True,
        private_agent_auto_reply=True,
        allowed_bot_users=frozenset({(bot.self_id, str(TELEGRAM_ID))}),
    )
    guest = AsyncMock(return_value=True)
    pilot = build_telegram_private_text_pilot(
        settings=lambda: settings,
        session=chat.factory,
        guest_allowed=guest,
        complete=None,
        tools=(),
    )
    event = Event.parse_event(_update("同一个私聊"))
    monkeypatch.setattr(chat.core, "_client", None)
    monkeypatch.setattr(chat.core, "_get_client", lambda *_args: None)
    assert await try_private_text_pilot(bot, event, now=_NOW) is None

    assert "已进入" in (await chat.ask("/对话"))[0]
    assert await try_private_text_pilot(bot, event, pilot=pilot, now=_NOW) is None
    guest.assert_not_awaited()
    assert "AI 服务尚未配置" in (await chat.ask("同一个私聊"))[0]
    assert "已退出" in (await chat.ask("/退出"))[0]
    assert not await chat.ask("同一个私聊")

    assert await try_private_text_pilot(bot, event, pilot=pilot, now=_NOW)
    assert "私聊 Agent 暂时不可用" in chat.sent[-1]


@pytest.mark.asyncio
async def test_entering_legacy_dialogue_during_generation_discards_pilot_reply(
    chat: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.pilot_gate import (
        TelegramPrivatePilotSettings,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.text_pilot import (
        build_telegram_private_text_pilot,
    )
    from src.plugins.yawn_telegram_ai_chat import try_private_text_pilot

    bot = chat.bot
    # Open and close once to establish the synthetic user's canonical mapping.
    assert "已进入" in (await chat.ask("/对话"))[0]
    assert "已退出" in (await chat.ask("/退出"))[0]
    settings = TelegramPrivatePilotSettings(
        pilot_enabled=True,
        private_agent_enabled=True,
        private_agent_auto_reply=True,
        allowed_bot_users=frozenset({(bot.self_id, str(TELEGRAM_ID))}),
    )

    async def complete(messages: Any, tools: Any, *, tool_choice: str) -> Any:
        assert (
            next(m["content"] for m in reversed(messages) if m["role"] == "user")
            == "待生成文本"
        )
        assert not tools and tool_choice == "none"
        assert "已进入" in (await chat.ask("/对话"))[0]
        return ChatCompletionMessage(role="assistant", content="不应重复回复")

    guest = AsyncMock(return_value=True)
    pilot = build_telegram_private_text_pilot(
        settings=lambda: settings,
        session=chat.factory,
        guest_allowed=guest,
        complete=complete,
        tools=(),
    )
    update = Event.parse_event(_update("待生成文本"))
    assert await try_private_text_pilot(bot, update, pilot=pilot, now=_NOW) is None
    assert len(chat.sent) == 1 and "已进入" in chat.sent[0]
    guest.assert_awaited_once()
