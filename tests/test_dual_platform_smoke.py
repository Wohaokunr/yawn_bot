"""两个真实适配器在同一 Driver、同一 SQLite 文件上分别处理一次群签到。"""

from __future__ import annotations

import asyncio
import importlib
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter as OneBotAdapter
from nonebot.adapters.onebot.v11 import Bot as OneBot
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.telegram import Bot as TelegramBot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response, WebSocket
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    async_scoped_session,
    async_sessionmaker,
    create_async_engine,
)
from test_telegram_group_transport import GROUP_ID, GROUP_TITLE, _group_update
from test_telegram_private_transport import PKG, QQ_BOT_ID, TELEGRAM_BOT_ID, TELEGRAM_ID
from test_telegram_private_transport import (
    core as core,  # noqa: PLC0414 - pytest fixture
)

if TYPE_CHECKING:
    from pathlib import Path

QQ_GROUP_ID = 10011
COMMAND = "/签到"


def _bots_with_mock_transports(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[OneBot, TelegramBot, list[dict[str, Any]], list[dict[str, Any]]]:
    driver = nonebot.get_driver()
    tg_type = importlib.import_module("src.yawn_telegram_adapter").Adapter
    driver.register_adapter(OneBotAdapter)
    driver.register_adapter(tg_type)
    qq_adapter = nonebot.get_adapter(OneBotAdapter)
    tg_adapter = nonebot.get_adapter(tg_type)
    qq = OneBot(qq_adapter, QQ_BOT_ID)
    tg = TelegramBot(tg_adapter, TELEGRAM_BOT_ID, config=BotConfig(token="600:stub"))
    tg.username = "YawnBot"

    qq_sends: list[dict[str, Any]] = []
    tg_sends: list[dict[str, Any]] = []

    async def websocket_send(frame: str) -> None:
        packet = json.loads(frame)
        if packet["action"] == "get_group_info":
            assert packet["params"]["group_id"] == QQ_GROUP_ID
            result = {"group_name": "QQ 测试群"}
        else:
            assert packet["action"] == "send_msg"
            qq_sends.append(packet["params"])
            result = {"message_id": 42}
        # 和反向 WebSocket 一样，在适配器开始等待 echo 后投递回执。
        asyncio.get_running_loop().call_soon(
            qq_adapter.json_to_event,
            {"status": "ok", "retcode": 0, "echo": packet["echo"], "data": result},
        )

    socket = AsyncMock(spec=WebSocket)
    socket.send.side_effect = websocket_send
    monkeypatch.setitem(qq_adapter.connections, QQ_BOT_ID, socket)

    async def telegram_request(setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        tg_sends.append(setup.json)
        message = _group_update(setup.json["text"])["message"]
        return Response(200, content=json.dumps({"ok": True, "result": message}))

    monkeypatch.setattr(tg_adapter, "request", telegram_request)

    return qq, tg, qq_sends, tg_sends


@pytest.mark.usefixtures("core")
@pytest.mark.asyncio
async def test_two_adapters_check_in_same_numeric_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qq, tg, qq_sends, tg_sends = _bots_with_mock_transports(monkeypatch)
    orm = importlib.import_module("nonebot_plugin_orm")
    user = importlib.import_module(PKG + "data_models.bot_user").BotUser
    group = importlib.import_module(PKG + "data_models.bot_group").BotGroup
    record = importlib.import_module(PKG + "data_models.checkin_record").CheckinRecord
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'shared.sqlite3'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    sessions = async_scoped_session(factory, scopefunc=lambda: "dual-smoke")
    monkeypatch.setattr(orm, "_session_factory", factory, raising=False)
    monkeypatch.setattr(orm, "_scoped_sessions", sessions, raising=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(orm.Model.metadata.create_all)

        event = OneBotAdapter.json_to_event(
            {
                "time": 1,
                "self_id": int(QQ_BOT_ID),
                "post_type": "message",
                "message_type": "group",
                "sub_type": "normal",
                "user_id": TELEGRAM_ID,
                "group_id": QQ_GROUP_ID,
                "message_id": 11,
                "message": COMMAND,
                "raw_message": COMMAND,
                "font": 0,
                "sender": {"nickname": "QQ 用户"},
            }
        )
        assert isinstance(event, GroupMessageEvent)
        await qq.handle_event(event)
        await sessions.remove()
        assert not tg_sends
        (qq_reply,) = qq_sends
        assert qq_reply["message_type"] == "group"
        assert qq_reply["group_id"] == QQ_GROUP_ID
        assert qq_reply["message"][0] == {
            "type": "at",
            "data": {"qq": str(TELEGRAM_ID)},
        }
        assert "签到成功" in qq_reply["message"][1]["data"]["text"]

        await tg.handle_event(Event.parse_event(_group_update(COMMAND)))
        await sessions.remove()
        assert len(qq_sends) == 1
        (tg_reply,) = tg_sends
        assert tg_reply["chat_id"] == str(GROUP_ID)
        assert "签到成功" in tg_reply["text"]

        async with factory() as db:
            rows = (
                await db.execute(
                    select(
                        user.platform,
                        user.platform_id,
                        user.nickname,
                        group.platform,
                        group.platform_id,
                        group.group_name,
                    )
                    .select_from(record)
                    .join(user, record.user_id == user.user_id)
                    .join(group, record.group_id == group.group_id)
                )
            ).all()
        assert sorted(tuple(row) for row in rows) == [
            ("qq", str(TELEGRAM_ID), "QQ 用户", "qq", str(QQ_GROUP_ID), "QQ 测试群"),
            (
                "telegram",
                str(TELEGRAM_ID),
                "Alice",
                "telegram",
                str(GROUP_ID),
                GROUP_TITLE,
            ),
        ]
    finally:
        await sessions.remove()
        await engine.dispose()
