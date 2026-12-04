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
    assert http.await_args is not None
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


@pytest.mark.asyncio
async def test_telegram_help_dispatch_uses_private_platform_identity_and_permissions(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    orm = importlib.import_module("nonebot_plugin_orm")
    adapter_type = importlib.import_module("src.yawn_telegram_adapter").Adapter
    catalog = importlib.import_module(PKG + "command_catalog")
    presence = importlib.import_module(PKG + "presence")
    help_page = importlib.import_module(PKG + "help_panel")
    identity = importlib.import_module(PKG + "platform.identity")
    bot_user = importlib.import_module(PKG + "data_models.bot_user").BotUser
    feature = importlib.import_module(
        PKG + "data_models.global_user_feature"
    ).GlobalUserFeature

    from sqlalchemy.ext.asyncio import (
        async_scoped_session,
        async_sessionmaker,
        create_async_engine,
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine)
    sessions = async_scoped_session(session_factory, scopefunc=lambda: "help-test")
    monkeypatch.setattr(orm, "_scoped_sessions", sessions, raising=False)
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            dep
            for dep in nb_message._event_preprocessors
            if dep.call in (core.telegram_private_only, presence.track_user)
        },
    )
    image_spy = AsyncMock()
    monkeypatch.setattr(help_page, "render_help_menu", image_spy)
    monkeypatch.setattr(help_page, "render_command_sections", image_spy)
    tg = frozenset({identity.Platform.TELEGRAM})
    commands = catalog.PluginCommandGroup(
        plugin_id="test.private.help",
        display_name="测试私聊",
        entrypoint="public_test",
        help_section="agent",
        commands=(
            catalog.CommandSpec(
                "public_test", "可用命令", scope="private", platforms=tg
            ),
            catalog.CommandSpec("qq_only_test", "只在 QQ"),
            catalog.CommandSpec(
                "group_only_test", "只在群", scope="group", platforms=tg
            ),
            catalog.CommandSpec(
                "disabled_test", "功能关闭", feature="info", platforms=tg
            ),
            catalog.CommandSpec(
                "admin_test",
                "需要管理权限",
                permission="superuser",
                platforms=tg,
            ),
        ),
    )
    hidden = ("qq_only_test", "group_only_test", "disabled_test", "admin_test")
    catalog.register_command_group(commands)
    tele = TelegramBot(
        adapter_type(nonebot.get_driver()),
        TELEGRAM_BOT_ID,
        config=BotConfig(token="600:stub"),
    )
    tele.username = "YawnBot"
    replies: list[str] = []

    async def request(setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        assert setup.json["chat_id"] == str(TELEGRAM_ID)
        assert not any(key in setup.json for key in ("parse_mode", "photo"))
        replies.append(setup.json["text"])
        return Response(200, content=json.dumps({"result": _update()["message"]}))

    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                lambda db: bot_user.metadata.create_all(
                    db, tables=[bot_user.__table__, feature.__table__]
                )
            )
        private_id = -1
        async with session_factory() as seed:
            seed.add(bot_user(user_id=TELEGRAM_ID))
            seed.add(
                bot_user(
                    user_id=private_id,
                    platform="telegram",
                    platform_id=str(TELEGRAM_ID),
                )
            )
            await seed.flush()
            seed.add(feature(user_id=TELEGRAM_ID, feature="info", enabled=True))
            seed.add(feature(user_id=private_id, feature="info", enabled=False))
            seed.add(feature(user_id=private_id, feature="checkin", enabled=False))
            await seed.commit()

        await _assert_private_help_replies(tele, replies, hidden)
        image_spy.assert_not_awaited()
    finally:
        catalog.unregister_command_group(commands.plugin_id)
        await sessions.remove()
        await engine.dispose()


async def _assert_private_help_replies(
    tele: TelegramBot, replies: list[str], hidden: tuple[str, ...]
) -> None:
    async def ask(text: str) -> str:
        replies.clear()
        await tele.handle_event(Event.parse_event(_update(text=text)))
        (reply,) = replies
        assert all(item not in reply for item in hidden)
        return reply

    menu = await ask("/help")
    assert "发送 /help 1" in menu and "/actions" in menu
    assert "/public_test" in menu
    assert "/签到" not in menu and "/面板" not in menu
    assert "/yawn_ping" in await ask("/help@YawnBot 1")
    assert "/public_test" in await ask("/help 群聊Agent")
    assert "没有这个选项" in await ask("/help ²")
    reply = await ask("/操作")
    assert "当前可做什么" in reply and "/public_test" in reply
    assert await ask("/actions") == reply
    assert await ask("/下一步") == reply

    replies.clear()
    await tele.handle_event(Event.parse_event(_update(text="1")))
    await tele.handle_event(Event.parse_event(_update(text="/help@AnotherBot")))
    await tele.handle_event(Event.parse_event(_update(text="/help", chat_type="group")))
    await tele.handle_event(Event.parse_event(_update(text="/helpful")))
    assert not replies
