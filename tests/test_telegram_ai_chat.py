"""真实分派、内存 SQLite 和离线模型流；不调用 Telegram 或外部模型。"""

import importlib
import json
import sys
from collections.abc import AsyncGenerator, AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
import pytest_asyncio
from nonebot import message as nb_message
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    async_scoped_session,
    async_sessionmaker,
    create_async_engine,
)
from test_telegram_private_transport import (
    PKG,
    ROOT,
    TELEGRAM_ID,
    _update,
    request_adapter,
)

_TELEGRAM_TEXT_LIMIT = 4096


@pytest_asyncio.fixture
async def chat(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    if nonebot.get_plugin("yawn_core") is None:
        nonebot.load_from_toml("pyproject.toml")
    assert nonebot.get_plugin("yawn_telegram_ai_chat")
    plugin = importlib.import_module("src.plugins.yawn_telegram_ai_chat")
    core = importlib.import_module(PKG + "ai_chat")
    orm = importlib.import_module("nonebot_plugin_orm")
    presence = importlib.import_module(PKG + "presence")
    transport = importlib.import_module(PKG + "telegram_private")
    user = importlib.import_module(PKG + "data_models.bot_user").BotUser
    feature = importlib.import_module(
        PKG + "data_models.global_user_feature"
    ).GlobalUserFeature
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine)
    scoped = async_scoped_session(factory, scopefunc=lambda: "chat-test")
    monkeypatch.setattr(orm, "_scoped_sessions", scoped, raising=False)
    monkeypatch.setattr(plugin, "_active", set())
    monkeypatch.setattr(plugin, "_SEND_INTERVAL", 0.0)
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            d
            for d in nb_message._event_preprocessors
            if d.call in (presence.track_user, transport.telegram_private_only)
        },
    )
    adapter = importlib.import_module("src.yawn_telegram_adapter").Adapter
    bot = Bot(adapter(nonebot.get_driver()), "600", config=BotConfig(token="600:stub"))
    bot.username = "YawnBot"
    sent: list[str] = []

    async def request(req: Request) -> Response:
        assert req.url.path.endswith("/sendMessage")
        assert req.json["chat_id"] == str(TELEGRAM_ID)
        assert "parse_mode" not in req.json
        assert json.loads(req.json["link_preview_options"]) == {"is_disabled": True}
        sent.append(req.json["text"])
        return Response(200, content=json.dumps({"result": _update()["message"]}))

    async def ask(text: str | None, *, chat_type: str = "private") -> list[str]:
        sent.clear()
        await bot.handle_event(
            Event.parse_event(_update(text=text, chat_type=chat_type))
        )
        return sent.copy()

    monkeypatch.setattr(adapter, "request", request_adapter(request))
    async with engine.begin() as connection:
        tables = [
            m.__table__ for m in (user, feature, core.ChatSession, core.ChatMessage)
        ]
        await connection.run_sync(
            lambda conn: orm.Model.metadata.create_all(conn, tables=tables)
        )
    try:
        async with factory() as db:
            db.add(user(user_id=TELEGRAM_ID))
            qq = await core._get_or_create_session(db, TELEGRAM_ID)
            await core.store_user_input(db, qq, "QQ secret", "QQ secret")
        yield SimpleNamespace(
            core=core,
            ask=ask,
            bot=bot,
            factory=factory,
            feature=feature,
            sent=sent,
            user=user,
        )
    finally:
        await scoped.remove()
        await engine.dispose()


@pytest.mark.asyncio
async def test_explicit_private_stream_with_isolated_history(
    chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = "<b>纯文本</b>" + "好" * 200 + "。"

    tail = "🌙" * (_TELEGRAM_TEXT_LIMIT + 1)

    async def chunks() -> AsyncGenerator[Any, None]:
        yield SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content=first))]
        )
        assert chat.sent == [first]  # 不是等完整回复再发送
        yield SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content=tail))]
        )

    stream = chunks()
    create = AsyncMock(return_value=SimpleNamespace())

    class Stream:
        def __aiter__(self) -> AsyncIterator[Any]:
            return stream

        async def close(self) -> None:
            await stream.aclose()

    create.return_value = Stream()
    monkeypatch.setattr(
        chat.core,
        "_client",
        SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        ),
    )
    agent = AsyncMock(
        side_effect=AssertionError("Telegram must never enter QQ private agent")
    )
    monkeypatch.setattr(chat.core, "_try_private_agent", agent)
    assert not await chat.ask("未主动开启")
    assert not await chat.ask("/对话@OtherBot")
    assert not await chat.ask("/对话", chat_type="supergroup")
    assert "已进入" in (await chat.ask("/对话@YawnBot"))[0]
    assert not await chat.ask(None)
    assert not await chat.ask("/unknown")
    assert "/help" in (await chat.ask("/help"))[0]
    segments = await chat.ask("你好")
    assert segments[0] == first and "".join(segments[1:]) == tail
    assert all(
        0 < len(text.encode("utf-16-le")) // 2 <= _TELEGRAM_TEXT_LIMIT
        for text in segments
    )
    assert "已退出" in (await chat.ask("/退出"))[0]
    assert not await chat.ask("不应送往模型")
    create.assert_awaited_once()
    assert create.await_args is not None
    assert create.await_args.kwargs["stream"] is True
    assert "tools" not in create.await_args.kwargs
    history = create.await_args.kwargs["messages"]
    assert history[1:] == [{"role": "user", "content": "你好"}]
    agent.assert_not_awaited()
    async with chat.factory() as db:
        history_rows = (
            await db.execute(
                select(
                    chat.core.ChatSession.user_id,
                    chat.core.ChatMessage.role,
                    chat.core.ChatMessage.content,
                )
                .join(chat.core.ChatMessage)
                .order_by(chat.core.ChatMessage.id)
            )
        ).all()
        assert history_rows == [
            (TELEGRAM_ID, "user", "QQ secret"),
            (-1, "user", "你好"),
            (-1, "assistant", "\n".join(segments)),
        ]


@pytest.mark.asyncio
async def test_no_key_one_shot_and_revoked_permission(
    chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat.core, "_client", None)
    monkeypatch.setattr(chat.core, "_get_client", lambda *_args: None)
    assert "AI 服务尚未配置" in (await chat.ask("/对话 第一次"))[0]
    assert not await chat.ask("单次不进入模式")
    assert "已进入" in (await chat.ask("/对话"))[0]
    async with chat.factory() as db:
        tg_id = await db.scalar(
            select(chat.user.user_id).where(chat.user.platform == "telegram")
        )
        db.add(chat.feature(user_id=tg_id, feature="ai_chat", enabled=False))
        await db.commit()
    assert "未开启" in (await chat.ask("禁用后"))[0]
    assert not await chat.ask("已退出模式")
    assert "未开启" in (await chat.ask("/对话 第二次"))[0]
    async with chat.factory() as db:
        assert (
            await db.scalars(
                select(chat.core.ChatMessage.content).order_by(chat.core.ChatMessage.id)
            )
        ).all() == ["QQ secret", "第一次"]
