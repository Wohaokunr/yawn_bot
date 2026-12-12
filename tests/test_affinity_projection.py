"""Persistent SQLite projection recovery; no production rows or network."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat
from test_telegram_private_transport import TELEGRAM_ID

__all__ = ["chat"]


def test_nullable_affinity_migration_preserves_existing_users(tmp_path: Path) -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "data/nonebot_plugin_orm/migrations/yawn_core"
        / "f19483a0d2fc_affinity_projection.py"
    )
    spec = importlib.util.spec_from_file_location("affinity_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.down_revision == "d1824f96ab33"
    assert migration.revision == "f19483a0d2fc"
    engine = create_engine(
        f"sqlite:///{tmp_path / 'synthetic.sqlite'}", connect_args={"timeout": 0}
    )
    try:
        # BotUser at d1824f96ab33, including a QQ and Telegram identity with
        # the same native ID. Each step commits on a separate transaction.
        with engine.begin() as db:
            db.exec_driver_sql("PRAGMA foreign_keys=ON")
            db.exec_driver_sql(
                "CREATE TABLE yawn_core_botuser (user_id BIGINT PRIMARY KEY NOT NULL, "
                "nickname VARCHAR(255), first_interaction_at DATETIME NOT NULL "
                "DEFAULT CURRENT_TIMESTAMP, last_interaction_at DATETIME, "
                "affinity INTEGER NOT NULL, platform VARCHAR(16) NOT NULL "
                "DEFAULT 'qq', "
                "platform_id VARCHAR(64) NOT NULL, "
                "CONSTRAINT uq_botuser_platform_identity "
                "UNIQUE(platform, platform_id))"
            )
            db.exec_driver_sql(
                "CREATE TABLE child (user_id BIGINT REFERENCES "
                "yawn_core_botuser ON DELETE CASCADE)"
            )
            db.exec_driver_sql(
                "INSERT INTO yawn_core_botuser "
                "(user_id, affinity, platform, platform_id) "
                "VALUES (45, 12, 'qq', '45'), (-7, 88, 'telegram', '45')"
            )
            db.exec_driver_sql("INSERT INTO child VALUES(45), (-7)")
            users = "SELECT * FROM yawn_core_botuser ORDER BY user_id"
            before = db.exec_driver_sql(users).all()
            unique = inspect(db).get_unique_constraints("yawn_core_botuser")
        with engine.begin() as db, Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
            assert db.exec_driver_sql(users).all() == [(*row, None) for row in before]
            db.exec_driver_sql(
                "UPDATE yawn_core_botuser SET pending_affinity='pending' "
                "WHERE user_id=-7"
            )
        with engine.begin() as db, Operations.context(MigrationContext.configure(db)):
            with pytest.raises(RuntimeError, match="不能直接回退"):
                migration.downgrade()
            assert db.exec_driver_sql(users).first() == (*before[0], "pending")
            db.exec_driver_sql("UPDATE yawn_core_botuser SET pending_affinity=NULL")
        with engine.begin() as db, Operations.context(MigrationContext.configure(db)):
            attempts = []

            @event.listens_for(db, "before_cursor_execute")
            def race_drop(_conn: Any, _cursor: Any, sql: str, *_args: Any) -> None:
                if "DROP COLUMN" in sql:
                    with (
                        engine.begin() as writer,
                        pytest.raises(OperationalError, match="locked"),
                    ):
                        writer.exec_driver_sql(
                            "UPDATE yawn_core_botuser SET pending_affinity='late' "
                            "WHERE user_id=-7"
                        )
                    attempts.append(sql)

            migration.downgrade()
            assert len(attempts) == 1
        with engine.begin() as db:
            assert db.exec_driver_sql(users).all() == before
            assert inspect(db).get_unique_constraints("yawn_core_botuser") == unique
            assert db.exec_driver_sql("SELECT * FROM child ORDER BY user_id").all() == [
                (-7,),
                (45,),
            ]
            assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["committed", "rolled_back", "changed", "published", "race", "moved"]
)
async def test_recover_after_reopening_database(  # noqa: C901, PLR0915
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chat: Any,
    outcome: str,
) -> None:
    from src.plugins.yawn_core import affinity_projection as projection
    from src.plugins.yawn_core import affinity_store as store

    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    scope = _scope("12")
    uid = _STORAGE_ID
    user = chat.user
    path = tmp_path / "users" / "telegram" / f"{TELEGRAM_ID}.json"
    marker = path.with_suffix(".pending")
    url = f"sqlite+aiosqlite:///{tmp_path / 'restart.db'}"
    engine = create_async_engine(url)
    account = projection.Owner(uid, str(TELEGRAM_ID), scope.bot_id)
    session = async_sessionmaker(engine)
    source = 123
    with store.user_files(uid, scope.actor.user):
        store.save(uid, {"nickname": "已有数据"})
        before = path.read_bytes()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(user.__table__.create)
            async with session() as db:
                db.add(
                    user(user_id=uid, platform="telegram", platform_id=str(TELEGRAM_ID))
                )
                await db.commit()
                await db.execute(text("BEGIN IMMEDIATE"))
                actor = await db.get(user, uid)
                assert actor is not None
                actor.affinity = 1
                with store.staged_record(uid) as stage:
                    stage.record["inventory"] = {"shield": 1}
                    stage.record["confirmed_actions"] = {"12": source}
                    fence, packed = account.prepare(stage, source)
                    await account.replace(db, None, packed)
                if outcome != "rolled_back":
                    await db.commit()
        finally:
            await engine.dispose()
        assert path.read_bytes() == before and marker.exists()
        assert "已有数据" not in marker.read_text()
        with pytest.raises(store.ProjectionPendingError):
            store.load(uid)
        with pytest.raises(store.ProjectionPendingError):
            store.save(uid, {"nickname": "不应覆盖"})
        with pytest.raises(store.ProjectionPendingError):
            store.delete(uid)

    engine = create_async_engine(url)
    session = async_sessionmaker(engine)
    account = projection.Owner(uid, str(TELEGRAM_ID), scope.bot_id)
    pending = select(user.pending_affinity).where(user.user_id == uid)
    try:
        with store.user_files(uid, scope.actor.user):
            other = projection.Owner(uid, str(TELEGRAM_ID), 34)
            async with session() as db:
                with pytest.raises(store.ProjectionPendingError):
                    await other.recover(db)
            assert path.read_bytes() == before
            if outcome in {"changed", "race"}:
                outside = b'{"nickname":"external edit"}'
                if outcome == "changed":
                    path.write_bytes(outside)
                else:
                    link = projection.os.link

                    def concurrent_write(src: Path, dst: Path) -> None:
                        if dst == path:
                            path.write_bytes(outside)
                        link(src, dst)

                    monkeypatch.setattr(projection.os, "link", concurrent_write)
                async with session() as db:
                    with pytest.raises(store.ProjectionPendingError):
                        await account.recover(db)
                assert path.read_bytes() == outside and marker.exists()
                async with session() as db:
                    assert await db.scalar(pending) == packed
                return

            if outcome == "moved":
                path.rename(projection._held(path, fence))
            if outcome == "published":

                async def lost_cleanup(*_args: Any) -> None:
                    raise SQLAlchemyError("interrupted")

                with monkeypatch.context() as patch:
                    patch.setattr(projection.Owner, "replace", lost_cleanup)
                    async with session() as db:
                        with pytest.raises(SQLAlchemyError):
                            await account.recover(db)
                assert marker.exists() and path.read_bytes() != before

                def no_second_write(*_args: Any) -> None:
                    pytest.fail("an already published projection was written twice")

                monkeypatch.setattr(projection, "_write_projection", no_second_write)
            async with session() as db:
                assert await account.recover(db) == (fence, outcome != "rolled_back")
            assert not marker.exists()
            async with session() as db:
                assert await account.recover(db) is None
                assert await db.scalar(pending) is None
                actor = await db.get(user, uid)
                assert actor is not None
                assert actor.affinity == int(outcome != "rolled_back")
            assert store.load(uid)["nickname"] == "已有数据"
            if outcome == "rolled_back":
                assert path.read_bytes() == before
            else:
                assert store.load(uid)["confirmed_actions"] == {"12": source}
                assert store.load(uid)["inventory"] == {"shield": 1}
    finally:
        await engine.dispose()
