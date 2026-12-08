"""真实 Telegram 分派与模拟 HTTP，验证群和 QQ 身份及角色的隔离。"""

from __future__ import annotations

import importlib
import json
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
import pytest_asyncio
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

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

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
        call = any_call.await_args
        assert call is not None
        (method, payload) = call.args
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


@pytest_asyncio.fixture
async def group_harness(  # noqa: PLR0915 - shared integration fixture
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Any]:
    adapter_type, fake = _bot()
    pacing = importlib.import_module(PKG + "platform.telegram_rate_limit")
    instant = 0.0

    async def advance(seconds: float) -> None:
        nonlocal instant
        instant += seconds

    # Exercise the production pacer without making command coverage wait on real time.
    fake.adapter._outbound_pacers[fake.self_id] = pacing.TelegramOutboundPacer(
        clock=lambda: instant, sleep=advance
    )
    orm = importlib.import_module("nonebot_plugin_orm")
    presence = importlib.import_module(PKG + "presence")
    models = {
        key: getattr(importlib.import_module(PKG + "data_models." + module), key)
        for module, key in (
            ("bot_user", "BotUser"),
            ("bot_group", "BotGroup"),
            ("user_group", "UserGroup"),
            ("group_feature", "GroupFeature"),
            ("user_feature", "UserFeature"),
            ("global_user_feature", "GlobalUserFeature"),
            ("checkin_record", "CheckinRecord"),
            ("checkin_user", "CheckinUser"),
            ("group_gift_receipt", "GroupGiftReceipt"),
            ("group_quest_claim", "GroupQuestClaim"),
            ("affinity_event", "AffinityEvent"),
            ("agent_audit", "AgentAudit"),
            ("agent_bot_bond", "AgentBotBond"),
            ("agent_media_asset", "AgentMediaAsset"),
            ("agent_media_cache", "AgentMediaCache"),
            ("agent_memory", "AgentMemory"),
            ("agent_memory", "AgentPrivacy"),
            ("agent_memory", "AgentRelation"),
            ("group_agent_config", "GroupAgentConfig"),
            ("group_agent_message", "GroupAgentMessage"),
        )
    }
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    sessions = async_scoped_session(factory, scopefunc=lambda: "group-core-test")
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
    role = {"status": "member", "user_id": TELEGRAM_ID}
    sent: list[str] = []
    expected_chat_id = GROUP_ID
    role_reads: list[tuple[str, str]] = []

    async def request(setup: Request) -> Response:
        if setup.url.path.endswith("/getChatMember"):
            role_reads.append((str(setup.json["chat_id"]), str(setup.json["user_id"])))
            if role["status"] == "unavailable":
                return Response(400, content='{"description":"not enough rights"}')
            return Response(
                200,
                content=json.dumps(
                    {
                        "result": _get_member_payload(
                            str(role["status"]), int(role["user_id"])
                        )
                    }
                ),
            )
        assert setup.url.path.endswith("/sendMessage")
        assert "parse_mode" not in setup.json
        assert setup.json["chat_id"] == str(expected_chat_id)
        sent.append(setup.json["text"])
        return Response(
            200, content=json.dumps({"result": _group_update("sent")["message"]})
        )

    async def ask(  # noqa: PLR0913 - independently vary Telegram event fields
        text: str,
        *,
        anonymous: bool = False,
        topic: bool = False,
        sender_id: int = TELEGRAM_ID,
        group_id: int = GROUP_ID,
        message_id: int = 11,
        entities: list[dict[str, Any]] | None = None,
        reply: dict[str, Any] | None = None,
    ) -> str:
        nonlocal expected_chat_id
        expected_chat_id = group_id
        sent.clear()
        update = _group_update(text, anonymous=anonymous)
        update["message"]["chat"]["id"] = group_id
        update["message"]["from"]["id"] = sender_id
        update["message"]["message_id"] = message_id
        if reply is not None:
            update["message"]["reply_to_message"] = deepcopy(reply)
        if entities is not None:
            update["message"]["entities"] = entities
        if topic:
            update["message"].update(is_topic_message=True, message_thread_id=91)
        if reply is None:
            await fake.handle_event(Event.parse_event(update))
        else:
            await fake.adapter._Adapter__handle_update(fake, update)
        assert len(sent) <= 1
        return sent[0] if sent else ""

    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: models["BotUser"].metadata.create_all(
                    db, tables=[model.__table__ for model in models.values()]
                )
            )
        yield models, factory, ask, role, role_reads
    finally:
        await sessions.remove()
        await engine.dispose()


@pytest.mark.asyncio
async def test_group_core_commands_keep_qq_and_other_group_data_out(
    group_harness: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models, factory, ask, _role, role_reads = group_harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    qq_affinity = 550
    async with factory() as db:
        db.add(
            models["BotUser"](
                user_id=TELEGRAM_ID, nickname="QQ 私人名", affinity=qq_affinity
            )
        )
        db.add(models["BotGroup"](group_id=GROUP_ID, group_name="同号 QQ 群"))
        db.add(
            models["GroupFeature"](group_id=GROUP_ID, feature="checkin", enabled=False)
        )
        await db.commit()
    store = importlib.import_module(PKG + "affinity_store")
    store.update(TELEGRAM_ID, lambda record: store.add_items(record, {"shield": 1}))
    qq_file = tmp_path / "users" / "qq" / f"{TELEGRAM_ID}.json"
    original = qq_file.read_bytes()

    assert "今天还未签到" in await ask("/签到状态")
    other_group_id = -999
    async with factory() as db:
        telegram_user = await db.scalar(
            select(models["BotUser"]).where(models["BotUser"].platform == "telegram")
        )
        db.add(
            models["BotGroup"](
                group_id=other_group_id,
                platform="telegram",
                platform_id="-20000",
                group_name="其他 Telegram 群",
            )
        )
        await db.flush()
        db.add(
            models["UserGroup"](group_id=other_group_id, user_id=telegram_user.user_id)
        )
        await db.flush()
        db.add(
            models["CheckinUser"](
                group_id=other_group_id,
                user_id=telegram_user.user_id,
                points=777,
            )
        )
        await db.commit()
    assert "签到成功" in await ask("/签到@YawnBot")
    assert "已经签到" in await ask("/签到")
    assert "今天已签到" in await ask("/我的签到")
    panel = await ask("/面板")
    assert "你的本群面板" in panel and "累计签到 1 天" in panel
    for forbidden in (
        "QQ 私人名",
        "同号 QQ 群",
        "550",
        "其他 Telegram 群",
        "777",
        "私聊",
    ):
        assert forbidden not in panel
    assert role_reads == []
    assert not await ask("/签到@AnotherBot")
    assert not await ask("/签到", anonymous=True)
    assert not await ask("/对话")
    assert "你的本群好感" in await ask("/好感")

    assert "当前可做什么" in await ask("/操作")
    assert role_reads == [(str(GROUP_ID), str(TELEGRAM_ID))]
    async with factory() as db:
        (record,) = (await db.scalars(select(models["CheckinRecord"]))).all()
        assert record.user_id != TELEGRAM_ID
        assert record.group_id not in {GROUP_ID, other_group_id}
        assert (await db.get(models["BotUser"], TELEGRAM_ID)).affinity == qq_affinity
        assert not (await db.get(models["GroupFeature"], (GROUP_ID, "checkin"))).enabled
    assert qq_file.read_bytes() == original
    assert (tmp_path / "users" / "telegram" / f"{TELEGRAM_ID}.json").exists()


@pytest.mark.asyncio
async def test_group_switches_require_fresh_role_and_filter_help(
    group_harness: Any,
) -> None:
    models, factory, ask, role, role_reads = group_harness
    assert "/群管理" not in await ask("/help")
    assert "只有已验证" in await ask("/群管理 关闭 签到")
    role["status"] = "administrator"
    assert "/群管理" in await ask("/help 群管理")
    assert "签到：开启" in await ask("/群管理")
    assert "用法" in await ask("/群管理 关闭 群聊 Agent")
    assert "用法" in await ask(f"/群管理 关闭 签到 {GROUP_ID}")
    assert "本群已关闭「签到」" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/签到")
    assert "未开启" in await ask("/签到状态")
    assert "/签到" not in await ask("/help 1")
    assert "本群签到对你未开启" in await ask("/面板")
    assert "本群已关闭「个人信息」" in await ask("/群管理 关闭 info")
    assert "未开启" in await ask("/面板")
    assert "/面板" not in await ask("/help 1")

    # 上一次是管理员，不代表下一次仍然授权。
    role["status"] = "member"
    assert "只有已验证" in await ask("/群管理 开启 签到")
    role["status"] = "unavailable"
    assert "只有已验证" in await ask("/群管理 开启 签到")
    role.update(status="creator", user_id=TELEGRAM_ID + 1)
    assert "只有已验证" in await ask("/群管理 开启 签到")
    assert "未开启" in await ask("/签到")
    role["user_id"] = TELEGRAM_ID
    assert "本群已开启「签到」" in await ask("/群管理 开启 签到")
    assert "今天还未签到" in await ask("/签到状态")
    async with factory() as db:
        features = (await db.scalars(select(models["GroupFeature"]))).all()
        assert {f.feature: f.enabled for f in features} == {
            "checkin": True,
            "info": False,
        }
        assert len({f.group_id for f in features}) == 1
    assert set(role_reads) == {(str(GROUP_ID), str(TELEGRAM_ID))}


@pytest.mark.asyncio
async def test_group_affinity_only_reads_current_active_telegram_members(
    group_harness: Any,
) -> None:
    models, factory, ask, role, _ = group_harness
    assert "本群好感：0 点" in await ask("/好感度@YawnBot")
    assert not await ask("/好感@AnotherBot")
    assert not await ask("/好感", anonymous=True)
    assert "私聊发送 /来信" in await ask("/来信")
    assert "还没有签到回忆" in await ask("/好感回忆")

    user, group, member = (models[k] for k in ("BotUser", "BotGroup", "UserGroup"))
    async with factory() as db:
        tg = await db.scalar(select(user).where(user.platform == "telegram"))
        here = await db.scalar(select(group).where(group.platform == "telegram"))
        row = await db.get(member, (here.group_id, tg.user_id))
        row.group_affinity = 12
        row.group_nickname = "本群名字"
        tg.nickname = "私聊昵称"
        tg.affinity = 888
        db.add_all(
            [
                group(group_id=-99, platform="telegram", platform_id="-100994"),
                user(user_id=TELEGRAM_ID, nickname="同号 QQ"),
                user(user_id=-77, platform="telegram", platform_id="771"),
            ]
        )
        await db.flush()
        db.add_all(
            [
                member(
                    group_id=-99,
                    user_id=tg.user_id,
                    group_nickname="外群",
                    group_affinity=50,
                ),
                member(
                    group_id=here.group_id,
                    user_id=TELEGRAM_ID,
                    group_nickname="错配 QQ",
                    group_affinity=70,
                ),
                member(
                    group_id=here.group_id,
                    user_id=-77,
                    group_nickname="已退出",
                    group_affinity=90,
                    is_active=False,
                ),
            ]
        )
        await db.commit()
    assert "本群好感：12 点" in await ask("/好感")
    ranking = await ask("/好感榜")
    # 当前用户的本群名可能被实时 presence 刷新，但不得回退至私聊昵称。
    assert "本群好感榜" in ranking and "12 点" in ranking
    assert all(
        s not in ranking
        for s in (
            "私聊昵称",
            "888",
            "外群",
            "错配 QQ",
            "已退出",
            "50 点",
            "70 点",
            "90 点",
        )
    )
    assert await ask("/好感权益")
    role["status"] = "administrator"
    assert "本群已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/好感榜")
    assert "未开启" in await ask("/好感")


@pytest.mark.asyncio
async def test_group_bond_views_do_not_load_personal_records_or_award_rewards(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, factory, ask, _, _ = group_harness
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    def private_access(*_args: object, **_kwargs: object) -> None:
        pytest.fail("group bond view accessed personal state")

    for module, function in (
        (plugin.store, "user_files"),
        (plugin.store, "load"),
        (plugin.store, "update"),
        (plugin.bond, "settle_bond"),
        (plugin.bond, "award_badges"),
    ):
        monkeypatch.setattr(module, function, private_access)

    assert "还没有签到回忆" in await ask("/我们的回忆@YawnBot")
    assert not await ask("/徽章@AnotherBot")
    assert not await ask("/徽章", anonymous=True)
    assert not await ask("/好感回忆", topic=True)
    assert "私聊发送 /来信" in await ask("/来信")
    user, group, member, record = (
        models[k] for k in ("BotUser", "BotGroup", "UserGroup", "CheckinRecord")
    )
    today = datetime.now(plugin.CHECKIN_TIMEZONE).date()
    first, last = today - timedelta(days=5), today - timedelta(days=2)
    global_points, local_points = 9999, 151
    other_gid, other_uid = -444, -555
    async with factory() as db:
        tg = await db.scalar(select(user).where(user.platform == "telegram"))
        here = await db.scalar(select(group).where(group.platform == "telegram"))
        uid, gid = tg.user_id, here.group_id
        tg.affinity = global_points
        (await db.get(member, (gid, uid))).group_affinity = local_points
        db.add_all(
            [
                user(user_id=TELEGRAM_ID),
                group(group_id=GROUP_ID),
                user(user_id=other_uid, platform="telegram", platform_id="22222"),
                group(group_id=other_gid, platform="telegram", platform_id="-99991"),
            ]
        )
        await db.flush()
        for g, u in [(GROUP_ID, TELEGRAM_ID), (gid, other_uid), (other_gid, uid)]:
            db.add(member(group_id=g, user_id=u, group_affinity=700))
        await db.flush()
        for g, u, day in [
            (gid, uid, first),
            (gid, uid, last),
            (gid, uid, today + timedelta(days=1)),
            (other_gid, uid, today),
            (gid, other_uid, today - timedelta(days=20)),
            (GROUP_ID, TELEGRAM_ID, today - timedelta(days=30)),
        ]:
            db.add(record(group_id=g, user_id=u, checkin_date=day, reward=12345))
        await db.commit()

    # Arguments never select an arbitrary member or become part of a public reply.
    memory = await ask("/好感回忆 @other-user")
    assert (
        memory == f"你的本群签到回忆：共 2 天。\n首次签到：{first}；最近签到：{last}。"
    )
    badges = await ask("/羁绊徽章 @other-user")
    assert "成为朋友：已达成" in badges and "挚友：151/600 点" in badges
    assert badges == await ask("/徽章")
    async with factory() as db:
        assert (await db.get(user, uid)).affinity == global_points
        assert (await db.get(member, (gid, uid))).group_affinity == local_points
        assert not (await db.scalars(select(models["AffinityEvent"]))).all()


@pytest.mark.asyncio
async def test_group_daily_fortune_is_scoped_readonly_and_resets_at_beijing_midnight(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, factory, ask, _, _ = group_harness
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")
    instant = datetime(2026, 12, 5, 15, 59, tzinfo=timezone.utc)

    class Clock:
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001, ANN206
            assert tz == plugin.CHECKIN_TIMEZONE
            return instant.astimezone(tz)

    monkeypatch.setattr(plugin, "datetime", Clock)

    def private_access(*_args: object, **_kwargs: object) -> None:
        pytest.fail("group fortune accessed private state or issued a reward")

    for module, name in (
        (plugin.store, "load"),
        (plugin.store, "update"),
        (plugin.store, "user_files"),
        (plugin.bond, "draw_fortune"),
        (plugin.affinity, "grant"),
    ):
        monkeypatch.setattr(module, name, private_access)
    assert not await ask("/抽签@AnotherBot")
    assert not await ask("/今日缘分", anonymous=True)
    assert not await ask("/今日缘分", topic=True)
    first = await ask("/抽签@YawnBot")
    assert "你的本群今日缘分" in first and "宜：" in first and "忌：" in first
    assert "不加分，不影响私聊抽签" in first
    user, group, member = (models[k] for k in ("BotUser", "BotGroup", "UserGroup"))
    async with factory() as db:
        actor = await db.scalar(select(user).where(user.platform == "telegram"))
        here = await db.scalar(select(group).where(group.platform == "telegram"))
        uid, gid = actor.user_id, here.group_id
        # Private profile and group balances must neither leak nor bias the draw.
        points = 987
        actor.nickname, actor.affinity = "私聊称呼", points
        (await db.get(member, (gid, uid))).group_affinity = points
        db.add(user(user_id=TELEGRAM_ID, nickname="同号 QQ", affinity=points))
        await db.commit()
    assert first == await ask("/今日缘分 @another_user")
    other_user = await ask("/抽签", sender_id=TELEGRAM_ID + 1)
    other_group = await ask("/今日缘分", group_id=GROUP_ID - 1)
    instant += timedelta(minutes=1)
    next_day = await ask("/抽签")
    async with factory() as db:
        uid2 = await db.scalar(
            select(user.user_id).where(
                user.platform == "telegram", user.platform_id == str(TELEGRAM_ID + 1)
            )
        )
        gid2 = await db.scalar(
            select(group.group_id).where(
                group.platform == "telegram", group.platform_id == str(GROUP_ID - 1)
            )
        )
        for reply, g, u, day in (
            (first, gid, uid, 5),
            (other_user, gid, uid2, 5),
            (other_group, gid2, uid, 5),
            (next_day, gid, uid, 6),
        ):
            assert reply == plugin.bond.group_fortune_text(g, u, date(2026, 12, day))
        replies = (first, other_user, other_group, next_day)
        assert len(set(replies)) == len(replies)
        assert (await db.get(user, uid)).affinity == points
        assert (await db.get(user, TELEGRAM_ID)).affinity == points
        assert (await db.get(member, (gid, uid))).group_affinity == points
        for name in ("CheckinUser", "AffinityEvent", "GroupQuestClaim"):
            assert not (await db.scalars(select(models[name]))).all()


@pytest.mark.asyncio
async def test_group_bond_views_respect_feature_policy_and_membership(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, _, ask, role, _ = group_harness
    plugin = importlib.import_module(PKG + "group_bond")
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    for name in ("羁绊徽章", "好感回忆", "今日缘分"):
        assert "未开启「签到」" in await ask(f"/{name}")
    assert "已开启" in await ask("/群管理 开启 签到")
    policy = plugin.load_policy().model_copy(deep=True)
    monkeypatch.setattr(plugin, "load_policy", lambda: policy)
    inactive = models["UserGroup"](group_id=-22, user_id=-33, is_active=False)
    db_guard = AsyncMock()
    for name in ("羁绊徽章", "好感回忆", "今日缘分"):
        for candidate in (None, inactive):
            assert "成员记录" in await plugin.group_relationship_view(
                db_guard, candidate, name, date(2026, 12, 5)
            )
    db_guard.execute.assert_not_awaited()
    policy.fortune.enabled = False
    assert "当前未开启" in await ask("/抽签")
    policy.fortune.enabled = True
    policy.badges_enabled = False
    assert "当前未开启" in await ask("/徽章")
    assert "还没有签到回忆" in await ask("/我们的回忆")
    policy.moments.enabled = False
    assert "当前未开启" in await ask("/我们的回忆")
    policy.enabled, policy.badges_enabled, policy.moments.enabled = False, True, True
    for name in ("羁绊徽章", "好感回忆", "今日缘分"):
        assert "当前未开启" in await ask(f"/{name}")


@pytest.mark.asyncio
async def test_group_shop_spends_only_here_and_keeps_inventory_private(
    group_harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, factory, ask, role, _ = group_harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    menu = await ask("/好感商店@YawnBot")
    assert "补签卡" in menu and "基础价" in menu and "已有" not in menu
    assert not await ask("/兑换@AnotherBot 补签卡")
    assert not await ask("/兑换 补签卡", anonymous=True)
    other_gid = -999
    starting_points, other_points, qq_points, price = 90, 777, 888, 80
    user, group, points = (models[k] for k in ("BotUser", "BotGroup", "CheckinUser"))
    async with factory() as db:
        tg = await db.scalar(select(user).where(user.platform == "telegram"))
        here = await db.scalar(select(group).where(group.platform == "telegram"))
        uid, gid = tg.user_id, here.group_id
        db.add_all(
            [
                user(user_id=TELEGRAM_ID),
                group(group_id=GROUP_ID),
                group(group_id=other_gid, platform="telegram", platform_id="-444"),
            ]
        )
        await db.flush()
        db.add_all(
            [
                points(user_id=uid, group_id=gid, points=starting_points),
                points(user_id=uid, group_id=other_gid, points=other_points),
                points(user_id=TELEGRAM_ID, group_id=GROUP_ID, points=qq_points),
            ]
        )
        await db.commit()

    assert "输入有效" in await ask("/兑换 补签卡 abc")
    assert "本群签到积分不足" in await ask("/兑换 补签卡 2")
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/兑换 补签卡")
    assert "已开启" in await ask("/群管理 开启 签到")
    reply = await ask("/兑换 补签卡")
    assert "兑换成功：补签卡×1" in reply
    assert all(word not in reply for word in ("余额", "已有", "777", "888"))
    async with factory() as db:

        async def balance(u: int, g: int) -> int:
            return await db.scalar(
                select(points.points).where(points.user_id == u, points.group_id == g)
            )

        assert await balance(uid, gid) == starting_points - price
        assert await balance(uid, other_gid) == other_points
        assert await balance(TELEGRAM_ID, GROUP_ID) == qq_points
    identity = importlib.import_module(PKG + "platform.identity")
    store = importlib.import_module(PKG + "affinity_store")
    actor = identity.ChatIdentity(
        identity.Platform.TELEGRAM, identity.IdentityKind.USER, str(TELEGRAM_ID)
    )
    with store.user_files(uid, actor):
        assert store.load(uid)["inventory"]["repair_card"] == 1
    assert not store.load(TELEGRAM_ID)["inventory"].get("repair_card")


def _json_files(path: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in path.rglob("*.json")}


@pytest.mark.asyncio
async def test_group_social_actions_use_local_unlocks_not_personal_rewards(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    models, factory, ask, role, _ = group_harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    user, group, member = (models[k] for k in ("BotUser", "BotGroup", "UserGroup"))
    tg_points, qq_points = 9999, 800
    assert "群内互动不加分" in await ask("/击掌@YawnBot")
    assert not await ask("/举高高@AnotherBot")
    assert not await ask("/摸头", anonymous=True)
    assert not await ask("/摸头", topic=True)
    async with factory() as db:
        uid = await db.scalar(select(user.user_id).where(user.platform == "telegram"))
        gid = await db.scalar(
            select(group.group_id).where(group.platform == "telegram")
        )
        tg = await db.get(user, uid)
        tg.affinity = tg_points
        db.add_all(
            [user(user_id=TELEGRAM_ID, affinity=qq_points), group(group_id=GROUP_ID)]
        )
        await db.flush()
        db.add(member(group_id=GROUP_ID, user_id=TELEGRAM_ID, group_affinity=qq_points))
        await db.commit()
    # Global or same-number QQ friendship must never unlock this group's actions.
    assert "尚未解锁" in await ask("/摸头")
    store = importlib.import_module(PKG + "affinity_store")
    identity = importlib.import_module(PKG + "platform.identity")
    actor = identity.ChatIdentity(
        identity.Platform.TELEGRAM, identity.IdentityKind.USER, str(TELEGRAM_ID)
    )
    with store.user_files(uid, actor):
        store.update(
            uid, lambda data: data.update(nickname="不许公开", inventory={"shield": 3})
        )
    files = _json_files(tmp_path)
    async with factory() as db:
        (await db.get(member, (gid, uid))).group_affinity = tg_points
        await db.commit()
    for alias in ("击掌", "摸头", "抱抱", "贴贴", "举高高"):
        reply = await ask("/" + alias)
        assert "群内互动不加分" in reply
        assert all(
            value not in reply for value in ("不许公开", "9999", "800", "shield")
        )
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/击掌")
    async with factory() as db:
        assert (await db.get(user, uid)).affinity == tg_points
        assert (await db.get(member, (gid, uid))).group_affinity == tg_points
        assert (await db.get(user, TELEGRAM_ID)).affinity == qq_points
        assert (
            await db.get(member, (GROUP_ID, TELEGRAM_ID))
        ).group_affinity == qq_points
        assert not (await db.scalars(select(models["AffinityEvent"]))).all()
    assert files == _json_files(tmp_path)


@pytest.mark.asyncio
async def test_group_task_view_counts_only_own_local_dates_without_settlement(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    models, factory, ask, role, _ = group_harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001, ANN206
            return cls(2026, 12, 3, 12, tzinfo=tz)  # Thursday

    monkeypatch.setattr(plugin, "datetime", FixedTime)
    today = FixedTime.now().date()
    assert "今天还未在本群签到" in await ask("/每日任务@YawnBot")
    assert not await ask("/周任务@AnotherBot")
    assert not await ask("/好感任务", anonymous=True)
    assert not await ask("/好感任务", topic=True)
    user, group, member, record = (
        models[k] for k in ("BotUser", "BotGroup", "UserGroup", "CheckinRecord")
    )
    other_gid = -999
    async with factory() as db:
        uid = await db.scalar(select(user.user_id).where(user.platform == "telegram"))
        gid = await db.scalar(
            select(group.group_id).where(group.platform == "telegram")
        )
        db.add_all(
            [
                user(user_id=TELEGRAM_ID),
                group(group_id=GROUP_ID),
                group(group_id=other_gid, platform="telegram", platform_id="-444"),
                user(user_id=-99, platform="telegram", platform_id="111"),
            ]
        )
        await db.flush()
        db.add_all(
            [
                member(group_id=GROUP_ID, user_id=TELEGRAM_ID),
                member(group_id=other_gid, user_id=uid),
                member(group_id=gid, user_id=-99),
            ]
        )
        await db.flush()
        for g, u, ago in (
            (gid, uid, 0),
            (gid, uid, 3),
            (gid, uid, 4),
            (gid, uid, -1),
            (gid, -99, 1),
            (other_gid, uid, 1),
            (GROUP_ID, TELEGRAM_ID, 1),
        ):
            db.add(
                record(
                    group_id=g,
                    user_id=u,
                    checkin_date=today - timedelta(days=ago),
                    reward=987,
                )
            )
        await db.commit()

    for command, fact, private in (
        ("每日任务", "今天已在本群签到", "好感任务"),
        ("周任务", "本周在本群签到 2 天", "周任务"),
    ):
        text = await ask("/" + command)
        assert fact in text and "私聊 /" + private in text
        assert "987" not in text
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/周任务")
    assert "未开启" in await ask("/每日任务")
    assert not _json_files(tmp_path / "users")

    # Global policy and local membership are independent of the group's feature flag.
    assert "已开启" in await ask("/群管理 开启 签到")
    inactive = member(group_id=gid, user_id=uid, is_active=False)
    assert "成员记录" in plugin._group_interact(inactive, "击掌", FixedTime.now())
    untouched_db = AsyncMock()
    assert "成员记录" in await plugin._group_task_activity(
        untouched_db, inactive, "周任务", FixedTime.now()
    )
    untouched_db.scalar.assert_not_awaited()
    policy = plugin.load_policy().model_copy(update={"enabled": False})
    monkeypatch.setattr(plugin, "load_policy", lambda: policy)
    for command in ("击掌", "好感任务", "周任务"):
        assert "未开启" in await ask("/" + command)


@pytest.mark.asyncio
async def test_group_personal_affinity_commands_only_offer_private_navigation(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, ask, role, _ = group_harness
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    def deny_private_access(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("group navigation touched private affinity files or handlers")

    private_commands = ("背包", "使用道具", "来信")
    for attr in ("user_files", "load", "update"):
        monkeypatch.setattr(plugin.store, attr, deny_private_access)
    for command in private_commands:
        monkeypatch.setitem(plugin._COMMANDS, f"/{command}", deny_private_access)
        text = await ask(f"/{command}@YawnBot 不公开的参数")
        assert f"私聊发送 /{command}" in text
        assert "不公开的参数" not in text
        assert not await ask(f"/{command}@OtherBot")
        assert not await ask(f"/{command}", anonymous=True)

    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    for command in private_commands:
        assert await ask(f"/{command}") == "当前会话未开启「签到」。"


@pytest.mark.asyncio
async def test_group_agent_memory_queries_and_confirmed_privacy(
    group_harness: Any,
) -> None:
    models, factory, ask, role, _ = group_harness
    assert "尚未" in await ask("/Agent记忆")
    async with factory() as db:
        tg_user = await db.scalar(
            select(models["BotUser"].user_id).where(
                models["BotUser"].platform == "telegram"
            )
        )
        tg_group = await db.scalar(
            select(models["BotGroup"].group_id).where(
                models["BotGroup"].platform == "telegram"
            )
        )
        db.add(models["BotGroup"](group_id=GROUP_ID, group_name="同号 QQ 群"))
        await db.flush()
        db.add_all(
            [
                models["GroupFeature"](
                    group_id=tg_group, feature="group_agent", enabled=True
                ),
                models["AgentMemory"](
                    group_id=tg_group,
                    subject_user_id=tg_user,
                    memory_type="profile",
                    memory_key="兴趣",
                    content="喜欢画画",
                ),
                models["AgentMemory"](
                    group_id=GROUP_ID,
                    subject_user_id=TELEGRAM_ID,
                    memory_type="profile",
                    memory_key="QQ-only",
                    content="QQ-only",
                ),
                models["AgentMemory"](
                    group_id=tg_group,
                    subject_user_id=tg_user,
                    memory_type="profile",
                    visibility="private",
                    memory_key="private",
                    content="private",
                ),
                models["GroupAgentMessage"](
                    group_id=tg_group, bot_id=-70, message_id=17, user_id=tg_user
                ),
                models["AgentRelation"](
                    group_id=tg_group,
                    subject_user_id=tg_user,
                    object_user_id=-64,
                    relation_type="同学",
                ),
            ]
        )
        await db.commit()

    for command in ("/Agent画像@YawnBot", f"/Agent画像 {TELEGRAM_ID}", "/Agent记忆"):
        reply = await ask(command)
        assert "喜欢画画" in reply
        assert "private" not in reply and "QQ-only" not in reply
    assert "找不到本群成员" in await ask("/Agent画像 909")
    assert "仅本群管理员" in await ask("/Agent清理")
    assert await ask("确认退出并删除") == ""
    assert "请另发" in await ask("/Agent隐私 退出")
    assert await ask("确认退出并删除", sender_id=301) == ""
    assert "已退出本群" in await ask("确认退出并删除")
    assert "已退出" in await ask("/Agent画像")
    assert "没有可查看的记忆" in await ask("/Agent记忆")
    async with factory() as db:
        assert (await db.get(models["AgentPrivacy"], (tg_group, tg_user))).opted_out
        assert await db.scalar(select(models["AgentRelation"])) is None
        assert await db.scalar(select(models["GroupAgentMessage"])) is None
        assert (await db.scalar(select(models["AgentMemory"]))).content == "QQ-only"
        db.add(
            models["AgentMemory"](
                group_id=tg_group, memory_key="复测", content="同群新记忆"
            )
        )
        await db.commit()

    assert "已恢复" in await ask("/Agent隐私 恢复")
    role["status"] = "administrator"
    assert "请另发" in await ask("/Agent清理 确认清理")
    role["status"] = "member"
    assert "已无权" in await ask("确认清理")
    assert "同群新记忆" in await ask("/Agent记忆")
    role["status"] = "administrator"
    assert "请另发" in await ask("/Agent清理")
    assert "已清理" in await ask("确认清理")
    async with factory() as db:
        assert (await db.scalar(select(models["AgentMemory"]))).content == "QQ-only"
