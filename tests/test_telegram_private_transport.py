"""真实 NoneBot 事件分派，使用内存中的 Telegram/OneBot Bot 和模拟 HTTP。"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot import message as nb_message
from nonebot.adapters.onebot.v11 import Adapter as OneBotAdapter
from nonebot.adapters.onebot.v11 import Bot as OneBot
from nonebot.adapters.telegram import Bot as TelegramBot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.adapters.telegram.event import Event, PrivateMessageEvent
from nonebot.drivers import Request, Response, Timeout

ROOT = Path(__file__).resolve().parents[1]
PKG = "src.plugins.yawn_core."
TELEGRAM_ID = 100
TELEGRAM_BOT_ID = "600"
QQ_BOT_ID = "900"
PING_TEXT = "/yawn_ping **原样** <b>测试</b>"


@pytest.fixture(scope="module")
def core() -> Any:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    if nonebot.get_plugin("yawn_core") is None:
        nonebot.load_from_toml("pyproject.toml")
    return importlib.import_module(PKG + "telegram_private")


def _update(
    text: str | None = PING_TEXT, *, chat_type: str = "private"
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "message_id": 11,
        "date": 1,
        "chat": {
            "id": TELEGRAM_ID if chat_type == "private" else -10011,
            "type": chat_type,
        },
        "from": {"id": TELEGRAM_ID, "is_bot": False, "first_name": "Alice"},
    }
    if text is None:
        message["photo"] = [
            {
                "file_id": "synthetic-photo",
                "file_unique_id": "synthetic",
                "width": 1,
                "height": 1,
            }
        ]
        message["caption"] = PING_TEXT
    else:
        message["text"] = text
    return {"update_id": 1, "message": message}


@pytest.mark.asyncio
async def test_dispatcher_receives_private_text_and_sends_literal_telegram_reply(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter_type = importlib.import_module("src.yawn_telegram_adapter").Adapter
    adapter = adapter_type(nonebot.get_driver())
    tele = TelegramBot(adapter, TELEGRAM_BOT_ID, config=BotConfig(token="600:stub"))
    tele.username = "YawnBot"
    http = AsyncMock()

    async def request(setup: Request) -> Response:
        await http(setup.url.path.rsplit("/", 1)[-1], setup.json)
        if setup.url.path.endswith("/getUpdates"):
            assert isinstance(setup.timeout, Timeout)
            expected_read = 35
            assert setup.timeout.read == expected_read
            return Response(200, content='{"result":[]}')
        result = _update()["message"]
        result["message_id"] = 12
        return Response(200, content=json.dumps({"result": result}))

    monkeypatch.setattr(adapter_type.__mro__[1], "request", request_adapter(request))
    # 保留真实的 Telegram 范围检查，隔离其他插件的数据库/后台依赖。
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            dep
            for dep in nb_message._event_preprocessors
            if dep.call is core.telegram_private_only
        },
    )
    event = Event.parse_event(_update())
    assert isinstance(event, PrivateMessageEvent)
    model = core.incoming_from_telegram(event)
    assert model.sender.platform.value == "telegram"
    assert model.sender.platform_id == str(TELEGRAM_ID)
    assert model.chat == model.sender
    assert model.text == PING_TEXT

    await tele.handle_event(event)
    http.assert_awaited_once()
    method, payload = http.await_args.args
    assert method == "sendMessage"
    assert payload["chat_id"] == str(TELEGRAM_ID)
    assert payload["text"] == "**原样** <b>测试</b>"
    assert json.loads(payload["link_preview_options"]) == {"is_disabled": True}
    assert "parse_mode" not in payload

    http.reset_mock()
    await tele.handle_event(Event.parse_event(_update(chat_type="supergroup")))
    await tele.handle_event(Event.parse_event(_update(text=None)))
    await tele.handle_event(Event.parse_event(_update(text="/yawn_ping@AnotherBot")))
    await tele.handle_event(Event.parse_event(_update(text="普通私聊不自动回复")))
    http.assert_not_awaited()

    assert await tele.get_updates(timeout=30) == []


def request_adapter(request: Any) -> Any:
    async def method(_adapter: Any, setup: Request) -> Response:
        return await request(setup)

    return method


def test_onebot_routes_and_bot_selection_stay_isolated(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter_type = importlib.import_module("src.yawn_telegram_adapter").Adapter
    driver = nonebot.get_driver()
    # OneBot 的反向 WebSocket 与 Telegram 适配器可注册到同一个 Driver。
    driver.register_adapter(OneBotAdapter)
    driver.register_adapter(adapter_type)
    assert {
        OneBotAdapter.get_name(),
        adapter_type.get_name(),
    } <= driver._adapters.keys()
    onebot = OneBot(driver._adapters[OneBotAdapter.get_name()], QQ_BOT_ID)
    tele = TelegramBot(
        driver._adapters[adapter_type.get_name()],
        TELEGRAM_BOT_ID,
        config=BotConfig(token="600:stub"),
    )
    monkeypatch.setattr(
        nonebot,
        "get_bots",
        lambda: {
            TELEGRAM_BOT_ID: tele,
            QQ_BOT_ID: onebot,
        },
    )
    selector = importlib.import_module(PKG + "platform.qq_bots")
    assert selector.get_qq_bot() is onebot
    assert selector.get_qq_bots() == {QQ_BOT_ID: onebot}
    monkeypatch.setattr(nonebot, "get_bots", lambda: {TELEGRAM_BOT_ID: tele})
    with pytest.raises(ValueError, match="no QQ bots"):
        selector.get_qq_bot()
    assert core.telegram_private_only
