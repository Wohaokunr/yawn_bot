"""The original private Agent can pick an approved sticker in a native reply."""

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from test_telegram_media_upload import _message, _success
from test_telegram_private_sticker_command import (
    _PNG,
    _QUERY,
    _directory,
    _index,
    _scope,
)
from test_telegram_private_sticker_intake import _collect
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_collected_sticker_is_reviewed_and_selected_by_the_same_agent_turn(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        auto_sticker as auto,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_intake as intake,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(
        auto, "load_settings", lambda: StickerSettings(private_daily_limit=1)
    )
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    own = _directory(tmp_path, _scope(bot.self_id))
    own.mkdir(parents=True)
    (own / "index.json").write_text('{"stickers":[]}', encoding="utf-8")
    monkeypatch.setattr(intake, "load_settings", StickerSettings)
    monkeypatch.setattr(
        intake.TelegramFileDownload, "download", AsyncMock(return_value=_PNG)
    )
    other = _directory(tmp_path, _scope(bot.self_id, user=TELEGRAM_ID + 1))
    _index(other, fields={"name": "不该出现的表情"})
    enrollment = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": enrollment,
        "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
        "YAWN_TELEGRAM_PRIVATE_AUTO_STICKER": "1",
        "YAWN_TELEGRAM_PRIVATE_STICKER_INTAKE": "1",
    }
    for key, value in config.items():
        monkeypatch.setenv(key, value)
    prompts: list[str] = []
    methods: list[str] = []

    async def complete(
        messages: Any, *_args: Any, **_kwargs: Any
    ) -> ChatCompletionMessage:
        prompts.append(str(messages))
        return ChatCompletionMessage(
            role="assistant",
            content=f"懂了。[表情:不该出现的表情][表情:{_QUERY}][表情:{_QUERY}]",
        )

    async def request(_adapter: Any, setup: Request) -> Response:
        methods.append(setup.url.path.rsplit("/", 1)[-1])
        return _success(_message(len(methods), TELEGRAM_ID))

    monkeypatch.setattr(type(bot.adapter), "request", request)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    try:
        await bot.adapter._Adapter__handle_update(
            bot, _collect(f"/收藏表情 {_QUERY} | 开心 俏皮")
        )
        assert methods == ["sendMessage"] and not prompts
        await _approve_collected_sticker(bot, chat, monkeypatch)
        methods.clear()
        await bot.handle_event(Event.parse_event(_update("你好")))
        await bot.handle_event(Event.parse_event(_update("再聊一句")))
    finally:
        matcher.destroy()
    assert len(prompts) == len(_EXPECTED_PROMPTS)
    assert "[表情:" in prompts[0] and _QUERY in prompts[0]
    assert "不该出现的表情" not in prompts[0]
    assert methods == ["sendMessage", "sendPhoto", "sendMessage"]
    usage = json.loads((own / "delivery-state" / "usage.json").read_bytes())
    assert usage["totals"]["private_sent"] == 1
    assert not (other / "delivery-state").exists()


async def _approve_collected_sticker(
    bot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.webui import deps
    from src.plugins.yawn_core.webui import telegram_private_access as review

    monkeypatch.setattr(review, "get_session", chat.factory)
    app = FastAPI()
    app.include_router(review.router)
    app.dependency_overrides[deps.admin_read_session] = lambda: None
    app.dependency_overrides[deps.admin_write_session] = lambda: None
    base = f"{review.API_PATH}/telegram-private-access/{bot.self_id}"
    path = f"{base}/{TELEGRAM_ID}/stickers"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as api:
        response = await api.get(path)
        assert response.is_success
        data = response.json()["data"]
        assert data["platform"] == "telegram"
        (entry,) = data["items"]
        assert entry["name"] == _QUERY and entry["tags"] == ["开心", "俏皮"]
        asset = f"{path}/{entry['ref']}"
        assert (await api.get(asset)).content == _PNG
        decision = await api.post(f"{asset}/approve")
        assert decision.json()["data"] == {"approved": True}


_EXPECTED_PROMPTS = (1, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["confirmed", "foreign", "revoked"])
async def test_explicit_private_sticker_tool_only_sends_requested_asset(  # noqa: PLR0915
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: "Path",
    case: str,
) -> None:
    from test_telegram_private_sticker_search_turn import _call

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        auto_sticker as auto,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(
        private_agent_config, "private_agent_tool_disclosure", "progressive"
    )
    monkeypatch.setattr(auto, "load_settings", StickerSettings)
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    own = _directory(tmp_path, _scope(bot.self_id))
    _index(own)
    other = "别人的表情"
    _index(
        _directory(tmp_path, _scope(bot.self_id, user=TELEGRAM_ID + 1)),
        fields={"name": other},
    )
    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
        "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
    }
    methods: list[str] = []
    results: list[dict[str, Any]] = []

    def send(call_id: str, name: str) -> dict[str, object]:
        return _call(
            call_id,
            "use_tool",
            {"tool": "stickers", "args": {"action": "send", "name": name}},
        )

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        if messages[-1]["role"] == "tool":
            results.extend(
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            )
            return ChatCompletionMessage(role="assistant", content="收到。")
        visible = next(
            tool["function"]["parameters"]["properties"]["tool"]["enum"]
            for tool in tools
            if tool["function"]["name"] == "use_tool"
        )
        assert ("stickers" in visible) is (case != "foreign")
        if case == "foreign":
            return ChatCompletionMessage(role="assistant", content="找不到。")
        if case == "revoked":
            config[enrollment] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    send("wrong", other),
                    send("right", _QUERY),
                    send("twice", _QUERY),
                ],
            }
        )

    async def request(_adapter: Any, setup: Request) -> Response:
        methods.append(setup.url.path.rsplit("/", 1)[-1])
        assert str(TELEGRAM_ID) in str(setup.data or setup.json)
        return _success(_message(len(methods), TELEGRAM_ID))

    monkeypatch.setattr(type(bot.adapter), "request", request)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot,
        environ=config,
        complete=complete,
    )
    assert matcher is not None
    try:
        name = other if case == "foreign" else _QUERY
        await bot.handle_event(Event.parse_event(_update(f"发我的表情：{name}")))
    finally:
        matcher.destroy()
    if case == "confirmed":
        assert not results[0]["ok"]
        assert results[1].get("result") == {"sent": True, "status": "confirmed"}
        assert not results[2]["result"]["sent"]
        assert methods == ["sendPhoto", "sendMessage"]
    else:
        assert not results
        assert "sendPhoto" not in methods
        assert not (own / "delivery-state").exists()
