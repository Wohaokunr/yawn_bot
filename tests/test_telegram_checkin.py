"""从 Telegram 事件分派到模拟 HTTP；不向线上服务发送请求。"""

from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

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
    TELEGRAM_BOT_ID,
    TELEGRAM_ID,
    _update,
    request_adapter,
)
from test_telegram_private_transport import (
    core as core_fixture,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

core = core_fixture
_TG_USER = -1
_TG_GROUP = -7
_QQ_GROUP = 700


def _model(name: str, cls: str) -> Any:
    return getattr(importlib.import_module(PKG + "data_models." + name), cls)


@pytest_asyncio.fixture
async def harness(core: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    assert nonebot.get_plugin("yawn_telegram_checkin") is not None
    orm = importlib.import_module("nonebot_plugin_orm")
    adapter = importlib.import_module("src.yawn_telegram_adapter").Adapter
    presence = importlib.import_module(PKG + "presence")
    models = {
        cls: _model(name, cls)
        for name, cls in (
            ("bot_user", "BotUser"),
            ("bot_group", "BotGroup"),
            ("user_group", "UserGroup"),
            ("global_user_feature", "GlobalUserFeature"),
            ("group_feature", "GroupFeature"),
            ("user_feature", "UserFeature"),
            ("affinity_event", "AffinityEvent"),
            ("checkin_record", "CheckinRecord"),
            ("checkin_user", "CheckinUser"),
        )
    }
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    sessions = async_scoped_session(maker, scopefunc=lambda: "telegram-checkin")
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
    tele = Bot(
        adapter(nonebot.get_driver()),
        TELEGRAM_BOT_ID,
        config=BotConfig(token="600:stub"),
    )
    tele.username = "YawnBot"
    replies: list[str] = []

    async def request(setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        assert str(setup.json["chat_id"]) == str(TELEGRAM_ID)
        assert not setup.json.get("parse_mode")
        replies.append(setup.json["text"])
        return Response(200, content=json.dumps({"result": _update()["message"]}))

    async def ask(text: str, *, chat: str = "private") -> str:
        replies.clear()
        await tele.handle_event(Event.parse_event(_update(text=text, chat_type=chat)))
        assert len(replies) <= 1
        return replies[0] if replies else ""

    monkeypatch.setattr(adapter, "request", request_adapter(request))
    try:
        async with engine.begin() as db:
            await db.run_sync(
                lambda conn: models["BotUser"].metadata.create_all(
                    conn, tables=[m.__table__ for m in models.values()]
                )
            )
        yield models, maker, ask
    finally:
        await sessions.remove()
        await engine.dispose()


async def _seed(models: dict[str, Any], maker: Any) -> None:
    user, group, member = (models[k] for k in ("BotUser", "BotGroup", "UserGroup"))
    async with maker() as db:
        db.add_all(
            [
                user(user_id=TELEGRAM_ID, affinity=25),
                user(
                    user_id=_TG_USER, platform="telegram", platform_id=str(TELEGRAM_ID)
                ),
                group(group_id=_QQ_GROUP, group_name="QQ 群"),
                group(
                    group_id=_TG_GROUP,
                    platform="telegram",
                    platform_id=str(_QQ_GROUP),
                    group_name="<TG 群>",
                ),
                group(
                    group_id=-8,
                    platform="telegram",
                    platform_id="701",
                    group_name="关闭的群",
                ),
                group(
                    group_id=-9,
                    platform="telegram",
                    platform_id="702",
                    group_name="已退出的群",
                ),
            ]
        )
        await db.flush()
        db.add_all(
            [
                member(user_id=TELEGRAM_ID, group_id=_QQ_GROUP),
                # 故意混入历史错配成员关系，不能向 QQ 群签到。
                member(user_id=_TG_USER, group_id=_QQ_GROUP),
                member(user_id=_TG_USER, group_id=_TG_GROUP),
                member(user_id=_TG_USER, group_id=-8),
                member(user_id=_TG_USER, group_id=-9, is_active=False),
                models["GroupFeature"](group_id=-8, feature="checkin", enabled=False),
            ]
        )
        await db.commit()


@pytest.mark.asyncio
async def test_no_membership_and_global_feature_switch(harness: Any) -> None:
    models, maker, ask = harness
    assert "没有可签到的 Telegram 群" in await ask("/签到")
    assert "没有可签到的 Telegram 群" in await ask("/签到状态")
    assert "/签到" in await ask("/help 1")
    assert not await ask("/签到@OtherBot")
    async with maker() as db:
        assert not (await db.scalars(select(models["BotGroup"]))).all()
    assert not await ask("/签到@OtherBot", chat="supergroup")
    async with maker() as db:
        # 群消息可登记成员，但发给其他 Bot 的命令不能写入签到。
        (seen_group,) = (await db.scalars(select(models["BotGroup"]))).all()
        assert seen_group.platform == "telegram"
        assert not (await db.scalars(select(models["CheckinRecord"]))).all()
        db.add(
            models["GlobalUserFeature"](
                user_id=_TG_USER, feature="checkin", enabled=False
            )
        )
        await db.commit()
    assert "未开启此功能" in await ask("/签到")
    assert "未开启此功能" in await ask("/签到状态")
    assert "/签到" not in await ask("/help 1")


@pytest.mark.asyncio
async def test_isolated_private_checkin_and_repeat(
    harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, maker, ask = harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    await _seed(models, maker)
    store = importlib.import_module(PKG + "affinity_store")
    # QQ 同号文件中放一张签到卡，不得被 Telegram 消费。
    today = importlib.import_module(PKG + "checkin_service").checkin_today().isoformat()
    store.update(TELEGRAM_ID, lambda row: row.update(lucky_day=today))
    qq_path = tmp_path / "users" / "qq" / f"{TELEGRAM_ID}.json"
    original_file = qq_path.read_bytes()
    before = await ask("/签到状态")
    assert "<TG 群>：未连签，累计 0 天，积分 0" in before
    reply = await ask("/签到@YawnBot")
    assert "<TG 群>：+" in reply and "好感 +2" in reply
    assert "今天已签" in await ask("/签到")
    status = await ask("/签到状态")
    assert "连签 1 天，累计 1 天" in status
    for hidden in ("QQ 群", "关闭的群", "已退出的群"):
        assert hidden not in before + reply + status
    async with maker() as db:
        for table in ("CheckinUser", "CheckinRecord", "AffinityEvent"):
            (row,) = (await db.scalars(select(models[table]))).all()
            assert (row.user_id, row.group_id) == (_TG_USER, _TG_GROUP)
        assert (await db.get(models["BotUser"], TELEGRAM_ID)).affinity == 25  # noqa: PLR2004
        assert (await db.get(models["BotUser"], _TG_USER)).affinity == 2  # noqa: PLR2004
    assert qq_path.read_bytes() == original_file
    assert _user_files(tmp_path) == {
        f"qq/{TELEGRAM_ID}.json",
        f"telegram/{TELEGRAM_ID}.json",
    }


def _user_files(root: Path) -> set[str]:
    users = root / "users"
    return {f.relative_to(users).as_posix() for f in users.rglob("*.json")}


@pytest.mark.asyncio
async def test_decay_uses_telegram_files_and_preserves_legacy_qq(
    harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, maker, _ask = harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    perks = importlib.import_module(PKG + "affinity_perks")
    now = datetime(2026, 6, 2, tzinfo=timezone.utc).replace(tzinfo=None)
    old = now - timedelta(days=20)
    qq_legacy = -55
    async with maker() as db:
        db.add(models["BotUser"](user_id=qq_legacy, affinity=100))
        db.add(
            models["BotUser"](
                user_id=_TG_USER,
                platform="telegram",
                platform_id=str(TELEGRAM_ID),
                affinity=100,
            )
        )
        await db.flush()
        for uid in (qq_legacy, _TG_USER):
            db.add(
                models["AffinityEvent"](
                    user_id=uid,
                    source="checkin",
                    delta=100,
                    balance_after=100,
                    note="",
                    day=old.date(),
                    created_at=old,
                )
            )
        await db.commit()
        assert await perks.run_decay(db, now=now) == {qq_legacy: 7, _TG_USER: 7}
        assert await perks.run_decay(db, now=now) == {}
    assert _user_files(tmp_path) == {
        f"qq/{qq_legacy}.json",
        f"telegram/{TELEGRAM_ID}.json",
    }


@pytest.mark.asyncio
async def test_batch_limit_counts_only_eligible_groups(harness: Any) -> None:
    models, maker, ask = harness
    group, member = models["BotGroup"], models["UserGroup"]
    limit = importlib.import_module(PKG + "checkin_service").MAX_BATCH_GROUPS
    await ask("/签到")  # 真实 presence 记录 Telegram 用户，不创建成员关系。
    async with maker() as db:
        for idx in range(1, limit + 4):
            db.add(
                group(
                    group_id=-idx,
                    platform="telegram",
                    platform_id=str(-100000 - idx),
                    group_name=f"群 {idx}",
                )
            )
            await db.flush()
            db.add(member(group_id=-idx, user_id=_TG_USER))
        # 新群的内部 ID 最小，排序最靠前；关闭它不能占掉批内名额。
        db.add(
            models["GroupFeature"](
                group_id=-(limit + 3), feature="checkin", enabled=False
            )
        )
        await db.commit()
    reply = await ask("/签到")
    assert reply.count("✅") == limit
    async with maker() as db:
        records = (await db.scalars(select(models["CheckinRecord"]))).all()
        assert len(records) == limit
        assert all(row.group_id != -(limit + 3) for row in records)


@pytest.mark.asyncio
async def test_private_panel_and_affinity_dispatch(
    harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, maker, ask = harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    assert nonebot.get_plugin("yawn_telegram_affinity") is not None
    await _seed(models, maker)
    panel = await ask("/面板@YawnBot")
    assert "Telegram 私聊" in panel and "可签到群：1 个" in panel
    assert "好感：陌生 · 0 点" in panel and "QQ" not in panel
    assert not await ask("/好感@AnotherBot")
    assert not await ask("/来信", chat="supergroup")
    assert "/好感" in await ask("/help 1")

    for command in (
        "/好感度",
        "/好感权益",
        "/好感榜",
        "/送礼",
        "/好感商店",
        "/兑换",
        "/背包",
        "/使用道具",
        "/每日任务",
        "/叫我",
        "/击掌",
        "/抽签",
        "/周任务",
        "/我们的回忆",
        "/徽章",
        "/来信",
    ):
        assert await ask(command), command

    async with maker() as db:
        db.add(
            models["GlobalUserFeature"](
                user_id=_TG_USER, feature="checkin", enabled=False
            )
        )
        await db.commit()
    assert "未开启此功能" in await ask("/背包")
    assert "/好感" not in await ask("/help 1")
    assert "好感" not in await ask("/面板")


@pytest.mark.asyncio
async def test_private_affinity_economy_and_ranking_are_platform_scoped(
    harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, maker, ask = harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    await _seed(models, maker)
    core_pkg = importlib.import_module(PKG.removesuffix("."))
    identity = importlib.import_module(PKG + "platform.identity")
    store = core_pkg.affinity_store
    today = core_pkg.checkin_service.checkin_today()
    store.update(TELEGRAM_ID, lambda rec: store.add_items(rec, {"shield": 2}))
    qq_file = tmp_path / "users" / "qq" / f"{TELEGRAM_ID}.json"
    qq_before = qq_file.read_bytes()
    hidden_balances = {
        (_QQ_GROUP, TELEGRAM_ID): 999,
        (_QQ_GROUP, _TG_USER): 555,
        (-8, _TG_USER): 444,
        (-9, _TG_USER): 333,
    }
    starting_balance, card_cost, gift_cost = 160, 80, 30
    async with maker() as db:
        for (gid, uid), points in {
            **hidden_balances,
            (_TG_GROUP, _TG_USER): starting_balance,
        }.items():
            db.add(
                models["CheckinUser"](
                    user_id=uid,
                    group_id=gid,
                    points=points,
                    total_days=2,
                    streak_days=2,
                    last_checkin_date=today - timedelta(days=3),
                )
            )
        # 历史错配 QQ 成员不能参加 Telegram 排行。
        db.add(
            models["UserGroup"](
                user_id=TELEGRAM_ID,
                group_id=_TG_GROUP,
                group_affinity=800,
            )
        )
        user = await db.get(models["BotUser"], _TG_USER)
        user.nickname = "Telegram 排行者"
        member = await db.get(models["UserGroup"], (_TG_GROUP, _TG_USER))
        member.group_affinity = 4
        await db.commit()

    assert f"你的签到积分：{starting_balance}" in await ask("/好感商店")
    assert "好感护盾" not in await ask("/背包")
    rank = await ask("/好感榜")
    assert "4 点" in rank and "800" not in rank
    assert "兑换成功" in await ask("/兑换 补签卡")
    assert "补签卡×1" in await ask("/背包")
    assert "用法" in await ask(f"/使用道具 补签卡 {_QQ_GROUP}")
    assert "补签成功" in await ask("/使用道具 补签卡")
    assert "花了" in await ask("/送礼 奶茶")
    assert "积分不够" in await ask("/兑换 补签卡")

    tg_identity = identity.ChatIdentity(
        identity.Platform.TELEGRAM, identity.IdentityKind.USER, str(TELEGRAM_ID)
    )
    with store.user_files(_TG_USER, tg_identity):
        store.update(
            _TG_USER,
            lambda rec: core_pkg.affinity_bond.queue_letter(
                rec, "朋友", core_pkg.affinity._beijing_now()
            ),
        )
    first_letter = await ask("/来信")
    assert "💌" in first_letter
    assert await ask("/来信") == first_letter
    assert qq_file.read_bytes() == qq_before
    async with maker() as db:
        summaries = models["CheckinUser"]
        for key, expected in hidden_balances.items():
            assert (await db.get(summaries, key)).points == expected
        telegram_summary = await db.get(summaries, (_TG_GROUP, _TG_USER))
        assert telegram_summary.points == starting_balance - card_cost - gift_cost
        assert telegram_summary.last_checkin_date == today - timedelta(days=1)
