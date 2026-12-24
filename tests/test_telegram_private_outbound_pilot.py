"""The opted-in private commands use the shared outbound endpoints."""

import json
from copy import deepcopy
from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from test_telegram_media_upload import _message
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update
from test_telegram_private_voice_delivery import _AUDIO
from test_telegram_voice_transcode import _wave

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_opted_in_native_voice_and_file_use_guarded_same_chat(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.metrics import render_prometheus, reset_metrics_for_tests
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        generated_voice_delivery as voice,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        outbound_turn as outbound,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.voice_transcode import (
        TelegramVoiceConversion,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    reset_metrics_for_tests()
    _, enable, _, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    enroll = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enroll: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
    }
    calls = []
    spoken = []

    async def request(_adapter: Any, setup: Request) -> Response:
        methods = (setup.url.path.rsplit("/", 1)[-1], setup)
        calls.append(methods)
        payload = setup.data if setup.files else setup.json
        assert payload is not None
        assert payload["chat_id"] == str(TELEGRAM_ID)
        return Response(
            200,
            content=json.dumps(
                {"ok": True, "result": _message(len(calls), TELEGRAM_ID)}
            ),
        )

    async def complete(*_args: Any, **_kwargs: Any) -> ChatCompletionMessage:
        return ChatCompletionMessage(role="assistant", content="已确认的一条回复")

    async def synthesize(text: str) -> bytes | None:
        spoken.append(text)
        if text == "当前离线":
            return None
        if text == "取消中":
            config[enroll] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
        return _wave()

    async def transcode(_data: bytes) -> Any:
        return TelegramVoiceConversion("ok", _AUDIO)

    monkeypatch.setattr(type(bot.adapter), "request", request)
    monkeypatch.setattr(outbound, "synthesize", synthesize)
    deepseek = outbound.deepseek
    assert not deepseek.DeepSeekConfig().deepseek_telegram_tts
    monkeypatch.setattr(deepseek.config, "deepseek_telegram_tts", False)
    monkeypatch.setattr(deepseek.config, "deepseek_qq_tts", True)
    monkeypatch.setattr(voice, "transcode_telegram_pcm_voice", transcode)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None

    async def dispatch(text: str) -> None:
        await bot.adapter._Adapter__handle_update(bot, deepcopy(_update(text=text)))

    try:
        await dispatch("/语音 不应该朗读")
        assert not calls and not spoken
        config["YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND"] = "1"
        await dispatch("/语音 不要发给语音服务")
        assert not spoken and len(calls) == 1
        assert calls[0][0] == "sendMessage"
        assert calls[0][1].json["text"] == "Telegram 私聊语音生成未开启。"
        calls.clear()
        monkeypatch.setattr(deepseek.config, "deepseek_telegram_tts", True)
        monkeypatch.setattr(deepseek.config, "deepseek_qq_tts", False)
        await bot.handle_event(Event.parse_event(_update(text="请答复")))
        await dispatch("/语音")
        assert spoken == ["已确认的一条回复"]
        await dispatch("/导出回复")
        expected = ["sendMessage", "sendVoice", "sendDocument"]
        assert [m for m, _ in calls] == expected
        assert calls[1][1].files[0][1][1] == _AUDIO
        assert calls[2][1].files[0][1][1] == "已确认的一条回复".encode()
        await dispatch("/语音 当前离线")
        expected.append("sendMessage")
        metric = (
            'yawnbot_transport_outbound_total'
            '{outcome="tts_to_notice",platform="telegram"} 1'
        )
        assert metric in render_prometheus().splitlines()
        await dispatch("/语音 取消中")
        assert spoken[-1] == "取消中"
        assert [m for m, _ in calls] == expected
    finally:
        matcher.destroy()
