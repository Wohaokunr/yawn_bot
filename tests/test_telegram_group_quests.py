"""本群任务的真实分派、交易冲突和账本迁移，全部使用合成数据。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_telegram_group_transport import (
    GROUP_ID,
    PKG,
    TELEGRAM_ID,
    core,
    group_harness,
)

__all__ = ["core", "group_harness"]  # pytest fixtures for the real dispatcher


@pytest.mark.asyncio
async def test_group_claim_dispatch_and_privacy(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    models, factory, ask, role, _ = group_harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001, ANN206
            return cls(2026, 12, 3, 12, tzinfo=tz)

    monkeypatch.setattr(plugin, "datetime", FixedTime)
    today = FixedTime.now().date()
    user, group, member, wallet, record, receipt = (
        models[k]
        for k in (
            "BotUser",
            "BotGroup",
            "UserGroup",
            "CheckinUser",
            "CheckinRecord",
            "GroupQuestClaim",
        )
    )
    assert "尚未达成" in await ask("/每日任务 领取")
    async with factory() as db:
        uid = await db.scalar(select(user.user_id).where(user.platform == "telegram"))
        gid = await db.scalar(
            select(group.group_id).where(group.platform == "telegram")
        )
        other_gid = -999
        start_balance = 80
        db.add_all(
            [
                user(user_id=TELEGRAM_ID, affinity=777),
                group(group_id=GROUP_ID),
                group(group_id=other_gid, platform="telegram", platform_id="-123"),
            ]
        )
        await db.flush()
        db.add_all(
            [
                member(user_id=TELEGRAM_ID, group_id=GROUP_ID),
                member(user_id=uid, group_id=other_gid),
            ]
        )
        await db.flush()
        for g, u in ((gid, uid), (GROUP_ID, TELEGRAM_ID), (other_gid, uid)):
            db.add(wallet(user_id=u, group_id=g, points=start_balance))
            for ago in (0, 1) if g == gid else (0, 1, 2):
                db.add(
                    record(
                        user_id=u,
                        group_id=g,
                        checkin_date=today - timedelta(days=ago),
                        reward=50,
                    )
                )
        await db.commit()
    assert "用法" in await ask("/周任务 领取 @someone")
    assert "尚未达成" in await ask("/周任务 领取")
    assert not await ask("/每日任务@AnotherBot 领取")
    assert not await ask("/每日任务 领取", anonymous=True)
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/每日任务 领取")
    assert "已开启" in await ask("/群管理 开启 签到")
    policy = plugin.load_policy()
    with monkeypatch.context() as patch:
        patch.setattr(
            plugin,
            "load_policy",
            lambda: policy.model_copy(
                update={
                    "quests": policy.quests.model_copy(update={"enabled": False}),
                    "weekly": policy.weekly.model_copy(update={"enabled": False}),
                }
            ),
        )
        assert "未开启" in await ask("/每日任务 领取")
        assert "未开启" in await ask("/周任务 领取")
    assert "/好感任务 领取" in await ask("/好感任务")
    assert "领取成功：+2 本群签到积分" in await ask("/每日任务@YawnBot 领取  ")
    assert "本期已领取 2" in await ask("/好感任务 领取")
    async with factory() as db:
        db.add(
            record(
                user_id=uid,
                group_id=gid,
                checkin_date=today - timedelta(days=2),
                reward=50,
            )
        )
        await db.commit()
    assert "领取成功：+5 本群签到积分" in await ask("/周任务 领取")
    assert "本期已领取 5" in await ask("/周任务")
    async with factory() as db:
        assert (await db.get(wallet, (gid, uid))).points == start_balance + 7
        assert (await db.get(wallet, (GROUP_ID, TELEGRAM_ID))).points == start_balance
        assert (await db.get(wallet, (other_gid, uid))).points == start_balance
        assert (await db.get(user, TELEGRAM_ID)).affinity == 777  # noqa: PLR2004
        assert (await db.get(user, uid)).affinity == 0
        assert (await db.get(member, (gid, uid))).group_affinity == 0
        assert {
            (r.group_id, r.user_id, r.quest_key, r.period_start)
            for r in (await db.scalars(select(receipt))).all()
        } == {
            (gid, uid, "daily_checkin", today),
            (gid, uid, "weekly_checkin", today - timedelta(days=today.weekday())),
        }
    assert not list((tmp_path / "users").rglob("*.json"))


@pytest.mark.asyncio
async def test_claim_database_race_and_rollback(
    core: Any,  # noqa: ARG001
    tmp_path: Path,
) -> None:
    quests = importlib.import_module(PKG + "group_quests")

    def model(module: str, name: str) -> Any:
        return getattr(importlib.import_module(PKG + "data_models." + module), name)

    user = model("bot_user", "BotUser")
    group = model("bot_group", "BotGroup")
    member, wallet, record, receipt = (
        quests.UserGroup,
        quests.CheckinUser,
        quests.CheckinRecord,
        quests.GroupQuestClaim,
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.sqlite3'}")
    factory = async_sessionmaker(engine)
    today = date(2026, 12, 3)
    uid, gid = -1, -11

    async def claim(day: date, quest: Any = quests.DAILY) -> str:
        async with factory.begin() as db:
            return await quests.checkin_task(db, gid, uid, quest, day, claim=True)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: user.metadata.create_all(
                    db,
                    tables=[
                        m.__table__
                        for m in (user, group, member, wallet, record, receipt)
                    ],
                )
            )
        async with factory.begin() as db:
            db.add(user(user_id=uid, platform="telegram", platform_id="1"))
            db.add(group(group_id=gid, platform="telegram", platform_id="-11"))
            db.add(member(user_id=uid, group_id=gid))
            for delta in (-1, 0, 1, 4, 5, 6):
                day = today + timedelta(days=delta)
                db.add(record(user_id=uid, group_id=gid, checkin_date=day, reward=10))
        assert "未发放" in await claim(today)  # records alone cannot create a wallet
        async with factory.begin() as db:
            db.add(wallet(user_id=uid, group_id=gid, points=0))
            (await db.get(member, (gid, uid))).is_active = False
        assert "未发放" in await claim(today)
        async with factory.begin() as db:
            assert not (await db.scalars(select(receipt))).all()
            (await db.get(member, (gid, uid))).is_active = True
            await db.execute(
                text(
                    "CREATE TRIGGER fail_credit BEFORE UPDATE ON yawn_core_checkinuser "
                    "BEGIN SELECT RAISE(ABORT, 'test credit failure'); END"
                )
            )
        with pytest.raises(IntegrityError, match="test credit failure"):
            await claim(today)
        async with factory.begin() as db:
            assert not (await db.scalars(select(receipt))).all()
            assert (await db.get(wallet, (gid, uid))).points == 0
            await db.execute(text("DROP TRIGGER fail_credit"))
        results = await asyncio.gather(*(claim(today) for _ in range(8)))
        assert sum("领取成功" in r for r in results) == 1
        assert all("领取成功" in r or "本期已领取" in r for r in results)
        assert "领取成功" in await claim(today + timedelta(days=1))
        async with factory() as db:
            rows = (await db.scalars(select(receipt))).all()
            assert {r.period_start for r in rows} == {today, today + timedelta(days=1)}
            assert (await db.get(wallet, (gid, uid))).points == 2 * quests.DAILY.points
        await _verify_weekly_rollover(claim, quests, today)
        async with factory() as db:
            assert (await db.get(wallet, (gid, uid))).points == 2 * (
                quests.DAILY.points + quests.WEEKLY.points
            )
    finally:
        await engine.dispose()


async def _verify_weekly_rollover(claim: Any, quests: Any, today: date) -> None:
    friday = today + timedelta(days=1)
    monday = today + timedelta(days=4)
    assert "领取成功" in await claim(friday, quests.WEEKLY)
    assert "本期已领取" in await claim(friday + timedelta(days=1), quests.WEEKLY)
    assert "尚未达成" in await claim(monday, quests.WEEKLY)
    assert "领取成功" in await claim(monday + timedelta(days=2), quests.WEEKLY)


def test_group_quest_migration_preserves_old_rows(tmp_path: Path) -> None:
    path = Path(__file__).resolve().parents[1] / (
        "data/nonebot_plugin_orm/migrations/yawn_core/a61d902ecf37_group_quest_claims.py"
    )
    spec = importlib.util.spec_from_file_location("group_quest_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.sqlite3'}")
    try:
        with (
            engine.begin() as conn,
            Operations.context(MigrationContext.configure(conn)),
        ):
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.exec_driver_sql(
                "CREATE TABLE yawn_core_usergroup (group_id INTEGER, user_id INTEGER, "
                "PRIMARY KEY(group_id, user_id))"
            )
            conn.exec_driver_sql("INSERT INTO yawn_core_usergroup VALUES (1,2)")
            conn.exec_driver_sql(
                "CREATE TABLE yawn_core_checkinuser (group_id INTEGER, "
                "user_id INTEGER, points INTEGER, PRIMARY KEY(group_id, user_id))"
            )
            conn.exec_driver_sql("INSERT INTO yawn_core_checkinuser VALUES (1,2,31)")
            migration.upgrade()
            row = (
                "INSERT INTO yawn_core_groupquestclaim VALUES "
                "(1,2,'daily_checkin','2026-12-03',2)"
            )
            conn.exec_driver_sql(row)
            with pytest.raises(IntegrityError):
                conn.exec_driver_sql(row)
            with pytest.raises(RuntimeError, match="不能直接回退"):
                migration.downgrade()
            assert (
                conn.exec_driver_sql(
                    "SELECT reward_points FROM yawn_core_groupquestclaim"
                ).scalar_one()
                == 2  # noqa: PLR2004
            )
            conn.exec_driver_sql("DELETE FROM yawn_core_groupquestclaim")
            migration.downgrade()
            assert "yawn_core_groupquestclaim" not in {
                r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master")
            }
            migration.upgrade()
            assert conn.exec_driver_sql("SELECT * FROM yawn_core_usergroup").all() == [
                (1, 2)
            ]
            assert conn.exec_driver_sql(
                "SELECT * FROM yawn_core_checkinuser"
            ).all() == [(1, 2, 31)]
            assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
    finally:
        engine.dispose()
