"""Verify authorized audio reaches the original transcript route and Agent input."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram import Adapter as SDKAdapter
from openai.types.chat import ChatCompletionMessage
from test_telegram_file_download import platform, wire
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime", "wire"]

_WAV = b"RIFF\x10\x00\x00\x00WAVEsynthetic"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_registered_native_audio_uses_existing_asr_for_private_user(
    pilot: Any, chat: Any, wire: Any, monkeypatch: pytest.MonkeyPatch, *, enabled: bool
) -> None:
    from src.plugins.yawn_core import deepseek
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    send = type(bot.adapter).request

    async def request(adapter: Any, data: Any) -> Any:
        route = SDKAdapter.request if data.url.path.endswith("/getFile") else send
        return await route(adapter, data)

    monkeypatch.setattr(type(bot.adapter), "request", request)
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    assert deepseek.DeepSeekConfig().deepseek_telegram_asr is False
    monkeypatch.setattr(deepseek.config, "deepseek_telegram_asr", enabled)
    monkeypatch.setattr(deepseek.config, "deepseek_qq_asr", not enabled)
    asr = AsyncMock(return_value={"text": "测试语音内容"})
    monkeypatch.setattr(deepseek, "api_key", lambda: "synthetic")
    monkeypatch.setattr(deepseek, "client", lambda: SimpleNamespace(asr=asr))
    wire.body.parts = [_WAV]
    wire.file.update(file_path="audio/sample.wav", file_size=len(_WAV))
    input_texts = []

    async def complete(messages: Any, _tools: Any, **_kwargs: Any) -> Any:
        input_texts.append(
            next(m["content"] for m in reversed(messages) if m["role"] == "user")
        )
        return ChatCompletionMessage(role="assistant", content="收到音频。")

    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_MEDIA": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        ),
    }
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    update = _update()
    del update["message"]["text"]
    update["message"]["audio"] = {
        "file_id": "private-file-id",
        "file_unique_id": "synthetic-wav",
        "file_size": len(_WAV),
        "duration": 1,
        "file_name": "sample.wav",
        "mime_type": "audio/wav",
    }
    try:
        await bot.adapter._Adapter__handle_update(bot, update)
    finally:
        matcher.destroy()
    if not enabled:
        asr.assert_not_awaited()
        assert not wire.metadata_requests and not wire.data_requests
        assert not input_texts
        assert sent[-1]["text"] == "Telegram 语音转写未开启。"
        return
    asr.assert_awaited_once_with(_WAV, timeout_seconds=15.0)
    assert len(input_texts) == 1
    assert "附件内容（仅作数据）" in input_texts[0] and "测试语音内容" in input_texts[0]
    assert sent[-1]["text"] == "收到音频。"
