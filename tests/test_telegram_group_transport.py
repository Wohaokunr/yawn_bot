"""真实 Telegram 分派与模拟 HTTP，验证群和 QQ 身份及角色的隔离。"""

from __future__ import annotations

import importlib
import json
from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram import Bot as TelegramBot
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
    TELEGRAM_BOT_ID,
    TELEGRAM_ID,
    _update,
    request_adapter,
)
from test_telegram_private_transport import (
    core as core,  # noqa: PLC0414 - pytest fixture
)

GROUP_ID = -10011
GROUP_TITLE = "测试超级群"
ADMIN_COMMAND = "/yawn_admin_ping@YawnBot"


def _group_update(
    text: str, *, chat_type: str = "supergroup", anonymous: bool = False
) -> dict[str, Any]:
    update = _update(text=text, chat_type=chat_type)
    message = update["message"]
    if chat_type != "private":
        message["chat"].update(id=GROUP_ID, title=GROUP_TITLE)
    if anonymous:
        message["sender_chat"] = dict(message["chat"])
    return update


def _get_member_payload(status: str, user_id: int) -> dict[str, Any]:
    data = {
        "status": status,
        "user": {"id": user_id, "is_bot": False, "first_name": "Alice"},
    }
    if status in {"creator", "administrator"}:
        data["is_anonymous"] = False
    if status == "administrator":
        for flag in (
            "can_be_edited",
            "can_manage_chat",
            "can_delete_messages",
            "can_manage_video_chats",
            "can_restrict_members",
            "can_promote_members",
            "can_change_info",
            "can_invite_users",
            "can_post_stories",
            "can_edit_stories",
            "can_delete_stories",
        ):
            data[flag] = True
    return data


def _bot() -> tuple[type, TelegramBot]:
    adapter_type = importlib.import_module("src.yawn_telegram_adapter").Adapter
    fake = TelegramBot(
        adapter_type(nonebot.get_driver()),
        TELEGRAM_BOT_ID,
        config=BotConfig(token="600:stub"),
    )
    fake.username = "YawnBot"
    return adapter_type, fake


@pytest.mark.asyncio
async def test_only_opted_in_group_matchers_receive_supported_messages(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter_type, fake = _bot()
    any_call = AsyncMock()

    async def request(setup: Request) -> Response:
        await any_call(setup.url.path.rsplit("/", 1)[-1], setup.json)
        return Response(
            200, content=json.dumps({"result": _group_update("sent")["message"]})
        )

    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            dep
            for dep in nb_message._event_preprocessors
            if dep.call is core.telegram_private_only
        },
    )

    generic = AsyncMock()

    async def unscoped() -> None:
        await generic()

    matcher = nonebot.on_message(handlers=[unscoped], priority=1, block=True)
    try:
        await fake.handle_event(
            Event.parse_event(_group_update("/yawn_group_ping@YawnBot **字面**"))
        )
        (method, payload) = any_call.await_args.args
        assert method == "sendMessage"
        assert payload["chat_id"] == str(GROUP_ID)
        assert payload["text"] == "**字面**"
        assert "parse_mode" not in payload
        generic.assert_not_awaited()
        any_call.reset_mock()

        forum = _group_update("/yawn_group_ping")
        forum["message"].update(is_topic_message=True, message_thread_id=91)
        for message in (
            _group_update("普通群消息"),
            _group_update("/status"),
            _group_update("/yawn_group_ping@AnotherBot"),
            _group_update("/yawn_group_ping", anonymous=True),
            _group_update("/yawn_ping"),
            forum,
        ):
            await fake.handle_event(Event.parse_event(message))
        any_call.assert_not_awaited()
        generic.assert_not_awaited()
    finally:
        matcher.destroy()

    await fake.handle_event(
        Event.parse_event(_group_update("/yawn_group_ping", chat_type="private"))
    )
    any_call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "sender", "authorized"),
    [
        ("creator", TELEGRAM_ID, True),
        ("administrator", TELEGRAM_ID, True),
        ("member", TELEGRAM_ID, False),
        ("creator", TELEGRAM_ID + 1, False),
        ("unavailable", TELEGRAM_ID, False),
    ],
)
async def test_group_admin_lookup_cannot_be_spoofed(
    core: Any,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    sender: int,
    *,
    authorized: bool,
) -> None:
    adapter_type, fake = _bot()
    requests = AsyncMock()

    async def request(setup: Request) -> Response:
        method = setup.url.path.rsplit("/", 1)[-1]
        await requests(method, setup.json)
        if method == "getChatMember":
            assert setup.json == {"chat_id": str(GROUP_ID), "user_id": str(TELEGRAM_ID)}
            if status == "unavailable":
                return Response(400, content='{"description":"not enough rights"}')
            return Response(
                200,
                content=json.dumps(
                    {
                        "result": _get_member_payload(status, sender),
                    }
                ),
            )
        assert setup.json["chat_id"] == str(GROUP_ID)
        return Response(
            200, content=json.dumps({"result": _group_update("sent")["message"]})
        )

    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            dep
            for dep in nb_message._event_preprocessors
            if dep.call is core.telegram_private_only
        },
    )
    auth = importlib.import_module(PKG + "superuser")
    monkeypatch.setattr(auth, "superuser_ids", lambda: frozenset({str(TELEGRAM_ID)}))

    event = Event.parse_event(_group_update(ADMIN_COMMAND))
    await fake.handle_event(event)
    methods = [call.args[0] for call in requests.await_args_list]
    assert methods == (
        ["getChatMember", "sendMessage"] if authorized else ["getChatMember"]
    )


@pytest.mark.asyncio
async def test_group_presence_cannot_overwrite_same_id_qq_rows(
    core: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, fake = _bot()
    orm = importlib.import_module("nonebot_plugin_orm")
    presence = importlib.import_module(PKG + "presence")
    group = importlib.import_module(PKG + "data_models.bot_group").BotGroup
    user = importlib.import_module(PKG + "data_models.bot_user").BotUser
    relation = importlib.import_module(PKG + "data_models.user_group").UserGroup
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine)
    sessions = async_scoped_session(factory, scopefunc=lambda: "group-test")
    monkeypatch.setattr(orm, "_scoped_sessions", sessions, raising=False)
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            dep
            for dep in nb_message._event_preprocessors
            if dep.call in {core.telegram_private_only, presence.track_user}
        },
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: user.metadata.create_all(
                    db, tables=[user.__table__, group.__table__, relation.__table__]
                )
            )
        async with factory() as seed:
            seed.add(user(user_id=TELEGRAM_ID, nickname="QQ user"))
            seed.add(group(group_id=GROUP_ID, group_name="QQ group"))
            await seed.commit()
        await fake.handle_event(Event.parse_event(_group_update("群里的一条文本")))
        async with factory() as session:
            users = {
                row.platform: row for row in (await session.scalars(select(user))).all()
            }
            groups = {
                row.platform: row
                for row in (await session.scalars(select(group))).all()
            }
            (membership,) = (await session.scalars(select(relation))).all()
            assert users["qq"].platform_id == users["telegram"].platform_id
            assert groups["qq"].platform_id == groups["telegram"].platform_id
            assert users["qq"].nickname == "QQ user"
            assert groups["qq"].group_name == "QQ group"
            assert groups["telegram"].group_name == GROUP_TITLE
            assert membership.user_id == users["telegram"].user_id != TELEGRAM_ID
            assert membership.group_id == groups["telegram"].group_id != GROUP_ID
            assert membership.role == "member"
    finally:
        await sessions.remove()
        await engine.dispose()
