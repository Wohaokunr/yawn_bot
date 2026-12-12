"""群礼物：真实 NoneBot 分派、文件 SQLite 事务竞争、增量迁移；无网络或真实账号。"""

# ruff: noqa: PLR2004 -- 独立的合成账本余额和预期固定值
from __future__ import annotations

import asyncio
import importlib
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_telegram_group_transport import (
    GROUP_ID,
    PKG,
    TELEGRAM_ID,
    core,
    group_harness,
)

__all__ = ["core", "group_harness"]


@pytest.mark.asyncio
async def test_group_gift_dispatch_is_private_data_independent(  # noqa: PLR0915
    group_harness: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, factory, ask, role, _ = group_harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    def no_private_access(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("group gifts must never touch private affinity or gift state")

    monkeypatch.setattr(plugin.store, "load", no_private_access)
    monkeypatch.setattr(plugin.store, "update", no_private_access)
    monkeypatch.setattr(plugin.economy, "send_gift", no_private_access)
    monkeypatch.setattr(plugin.affinity, "grant", no_private_access)
    user, group, member, wallet, event, receipt = (
        models[k]
        for k in (
            "BotUser",
            "BotGroup",
            "UserGroup",
            "CheckinUser",
            "AffinityEvent",
            "GroupGiftReceipt",
        )
    )
    text_menu = await ask("/送礼@YawnBot")
    assert "本群礼物" in text_menu and "手写信" in text_menu
    assert "1 到" in await ask("/送礼 candy 999999999999999")
    assert "名称不匹配" in await ask("/送礼 果")
    assert not await ask("/送礼@AnotherBot 糖果")
    assert not await ask("/送礼 糖果", anonymous=True)
    async with factory.begin() as db:
        tg = (await db.scalars(select(user).where(user.platform == "telegram"))).one()
        tg.affinity = 900
        uid = tg.user_id
        gid = await db.scalar(
            select(group.group_id).where(group.platform == "telegram")
        )
        other = -999
        db.add_all(
            [
                user(user_id=TELEGRAM_ID, affinity=800),
                group(group_id=GROUP_ID),
                group(group_id=other, platform="telegram", platform_id="-999"),
            ]
        )
        await db.flush()
        db.add_all(
            [
                member(user_id=TELEGRAM_ID, group_id=GROUP_ID, group_affinity=700),
                member(user_id=uid, group_id=other, group_affinity=600),
            ]
        )
        await db.flush()
        for g, u, value in (
            (gid, uid, 20),
            (other, uid, 650),
            (GROUP_ID, TELEGRAM_ID, 750),
        ):
            db.add(wallet(group_id=g, user_id=u, points=value))
    offer = await ask("/送礼 资格", message_id=23)
    assert "未送礼或扣分" in offer and "10 积分，可送" in offer
    assert "本群积分不足" in offer and "900" not in offer
    assert "本群等级：" in await ask("/我的好感")
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/送礼 糖果", message_id=27)
    assert "已开启" in await ask("/群管理 开启 签到")
    assert "未达到" in await ask(
        "/送礼 手写信", message_id=24
    )  # global level cannot unlock group gifts
    assert "积分不足" in await ask("/送礼 奶茶", message_id=26)  # only this group pays
    success = await ask("/送礼@YawnBot 🍬 2", message_id=27)
    assert "花了 20 本群签到积分" in success
    assert "未重复扣分" in await ask("/送礼 糖果 2", message_id=27)
    assert "2/30" in await ask("/徽章")
    assert "10 积分，本群积分不足" in await ask("/送礼 资格", message_id=28)
    async with factory() as db:
        settled = await db.get(receipt, (gid, 27))
        assert settled.gain > 0 and settled.quantity == 2
        assert (await db.get(member, (gid, uid))).group_affinity == settled.gain
        assert (await db.get(wallet, (gid, uid))).points == 0
        assert (await db.get(wallet, (other, uid))).points == 650
        assert (await db.get(wallet, (GROUP_ID, TELEGRAM_ID))).points == 750
        assert (await db.get(member, (other, uid))).group_affinity == 600
        assert (await db.get(member, (GROUP_ID, TELEGRAM_ID))).group_affinity == 700
        assert (await db.get(user, uid)).affinity == 900
        assert (await db.get(user, TELEGRAM_ID)).affinity == 800
        assert not (await db.scalars(select(event))).all()
        assert {r.message_id for r in (await db.scalars(select(receipt))).all()} == {
            24,
            26,
            27,
        }
    assert not list(tmp_path.rglob("*.json"))  # noqa: ASYNC240 - synthetic files only


@pytest.mark.asyncio
async def test_group_gift_concurrent_quota_rollback_and_replay(
    core: Any,  # noqa: ARG001 - plugin initialization fixture
    tmp_path: Path,
) -> None:
    gifts = importlib.import_module(PKG + "group_gifts")
    policy = importlib.import_module(PKG + "affinity_policy").AffinityPolicy(
        favorite_multiplier=1, gift_affinity_daily_cap=3
    )
    user, group, member, wallet, receipt = (
        getattr(gifts, k)
        for k in ("BotUser", "BotGroup", "UserGroup", "CheckinUser", "GroupGiftReceipt")
    )
    uid, gid = -2, -3
    now = datetime(2026, 12, 5, 15, tzinfo=timezone(timedelta(hours=8)))
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.sqlite'}")
    sessions = async_sessionmaker(engine)

    async def send(
        message: int, arg: str = "奶茶", days: int = 0, pol: Any = policy
    ) -> str:
        async with sessions.begin() as db:
            return await gifts.group_gift(
                db,
                gifts.GroupGiftRequest(gid, uid, message, now + timedelta(days=days)),
                arg,
                pol,
            )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: user.metadata.create_all(
                    db,
                    tables=[
                        m.__table__ for m in (user, group, member, wallet, receipt)
                    ],
                )
            )
        async with sessions.begin() as db:
            db.add_all(
                [
                    user(user_id=uid, platform="telegram", platform_id="2"),
                    group(group_id=gid, platform="telegram", platform_id="-3"),
                ]
            )
            await db.flush()
            db.add(member(group_id=gid, user_id=uid, is_active=False))
        assert "成员不可用" in await send(1)
        async with sessions.begin() as db:
            assert await db.get(receipt, (gid, 1)) is None
            (await db.get_one(member, (gid, uid))).is_active = True
        assert "尚未签到" in await send(1)
        async with sessions.begin() as db:
            db.add(wallet(group_id=gid, user_id=uid, points=1000))
            await db.execute(
                text(
                    "CREATE TRIGGER fail_gift BEFORE UPDATE ON yawn_core_usergroup "
                    "BEGIN SELECT RAISE(ABORT, 'affinity failure'); END"
                )
            )
        assert "未重复扣分" in await send(1)  # replay of rejected message after credit
        assert "未开启" in await send(
            2, pol=policy.model_copy(update={"enabled": False})
        )
        with pytest.raises(IntegrityError, match="affinity failure"):
            await send(2)
        async with sessions.begin() as db:
            assert await db.get(receipt, (gid, 2)) is None
            assert (await db.get_one(wallet, (gid, uid))).points == 1000
            await db.execute(text("DROP TRIGGER fail_gift"))
        assert (
            sum("花了" in r for r in await asyncio.gather(*(send(2) for _ in range(8))))
            == 1
        )
        contention = await asyncio.gather(*(send(i) for i in range(3, 11)))
        assert sum("好感 +1" in r for r in contention) == 1
        assert sum("已达上限" in r for r in contention) == 7
        assert "未重复扣分" in await send(2, days=1)
        assert "次数" in await send(20, "candy 4", days=1)
        assert "本群好感 +3" in await send(21, "candy 3", days=1)
        assert "次数" in await send(22, "candy", days=1)
        async with sessions.begin() as db:
            assert (await db.get_one(wallet, (gid, uid))).points == 910
            assert (await db.get_one(member, (gid, uid))).group_affinity == 6
            (await db.get_one(member, (gid, uid))).group_affinity = 600
        expected = importlib.import_module(
            PKG + "affinity_economy"
        ).price_after_discount(80, policy.perks("挚友").shop_discount_pct)
        assert f"花了 {expected} 本群签到积分" in await send(23, "手写信", days=2)
        await _verify_competing_debits(sessions, gifts, send, gid, uid)
    finally:
        await engine.dispose()


async def _verify_competing_debits(
    sessions: Any, gifts: Any, send: Any, gid: int, uid: int
) -> None:
    async with sessions.begin() as db:
        (await db.get(gifts.UserGroup, (gid, uid))).group_affinity = 0
        (await db.get(gifts.CheckinUser, (gid, uid))).points = 10
    competing_debits = await asyncio.gather(
        *(send(i, "candy", days=3) for i in range(30, 38))
    )
    assert sum("花了" in reply for reply in competing_debits) == 1
    assert sum("积分不足" in reply for reply in competing_debits) == 7
    async with sessions.begin() as db:
        assert (await db.get(gifts.CheckinUser, (gid, uid))).points == 0
        assert (await db.get(gifts.UserGroup, (gid, uid))).group_affinity == 1


def test_group_gift_receipt_migration_roundtrip(tmp_path: Path) -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "data/nonebot_plugin_orm/migrations/yawn_core"
        / "b591de306f24_group_gift_receipts.py"
    )
    spec = importlib.util.spec_from_file_location("gift_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.sqlite'}")
    try:
        with (
            engine.begin() as conn,
            Operations.context(MigrationContext.configure(conn)),
        ):
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.exec_driver_sql(
                "CREATE TABLE yawn_core_usergroup (group_id INTEGER, user_id INTEGER, "
                "group_affinity INTEGER, PRIMARY KEY(group_id,user_id))"
            )
            conn.exec_driver_sql("INSERT INTO yawn_core_usergroup VALUES(1,2,777)")
            migration.upgrade()
            stmt = (
                "INSERT INTO yawn_core_groupgiftreceipt "
                "VALUES(1,12,2,'2026-12-05','candy',1,10,1)"
            )
            conn.exec_driver_sql(stmt)
            with pytest.raises(IntegrityError):
                conn.exec_driver_sql(stmt)
            with pytest.raises(IntegrityError):
                conn.exec_driver_sql(
                    "INSERT INTO yawn_core_groupgiftreceipt "
                    "VALUES(1,13,99,'2026-12-05','candy',1,10,1)"
                )
            with pytest.raises(RuntimeError, match="不能直接回退"):
                migration.downgrade()
            assert (
                conn.exec_driver_sql(
                    "SELECT gain FROM yawn_core_groupgiftreceipt"
                ).scalar_one()
                == 1
            )
            conn.exec_driver_sql("DELETE FROM yawn_core_groupgiftreceipt")
            migration.downgrade()
            assert not inspect(conn).has_table("yawn_core_groupgiftreceipt")
            migration.upgrade()
            assert conn.exec_driver_sql("SELECT * FROM yawn_core_usergroup").all() == [
                (1, 2, 777)
            ]
            assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
    finally:
        engine.dispose()
