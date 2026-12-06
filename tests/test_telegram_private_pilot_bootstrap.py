"""Test explicit service activation without a live Telegram or AI account."""

from typing import Any
from unittest.mock import Mock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]

_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT"
_ENROLLMENT = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"


def test_invalid_or_missing_activation_never_registers(platform: Any) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_pilot_bootstrap import (
        install_configured_telegram_private_pilot,
    )

    assert platform is not None  # Initializes the plugin environment.
    register = Mock()
    for config in (
        {},
        {_FLAG: "true", _ENROLLMENT: "12:23:-4"},
        {_FLAG: "1", _ENROLLMENT: ""},
        {_FLAG: "1", _ENROLLMENT: "12:23:-4,12:23:-4"},
        {_FLAG: "1", _ENROLLMENT: "12:23:-4,12:23:-5"},
        {_FLAG: "1", _ENROLLMENT: "12:23:-4,*"},
        {_FLAG: "1", _ENROLLMENT: "12:23:-9999999999999999999"},
    ):
        assert (
            install_configured_telegram_private_pilot(register, environ=config) is None
        )
    register.assert_not_called()


@pytest.mark.asyncio
async def test_opt_in_registers_scoped_handler_and_respects_revocation(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    event = Event.parse_event(_update("试点激活"))
    config = {_FLAG: "1", _ENROLLMENT: f"12:{event.get_user_id()}:{_STORAGE_ID}"}
    calls = []

    async def complete(messages: Any, *_args: Any, **_kwargs: Any) -> Any:
        calls.append(messages)
        return ChatCompletionMessage(role="assistant", content="已授权的私聊")

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    try:
        await bot.handle_event(Event.parse_event(_update("群消息", chat_type="group")))
        assert not calls and not sent
        await bot.handle_event(event)
        assert len(calls) == len(sent) == 1
        assert sent[0]["text"] == "已授权的私聊"
        config[_ENROLLMENT] = f"12:{event.get_user_id()}:{_STORAGE_ID - 1}"
        await bot.handle_event(event)
        assert len(calls) == len(sent) == 1
        await bot.handle_event(Event.parse_event(_update("/对话")))
        assert "已进入" in sent[-1]["text"]
    finally:
        matcher.destroy()
