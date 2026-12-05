"""Offline SQLite rehearsal for adding and removing a group-only nickname."""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine


def test_nickname_migration_preserves_linked_memberships(tmp_path: Path) -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "data/nonebot_plugin_orm/migrations/yawn_core"
        / "e3f71a862dc9_group_affinity_nickname.py"
    )
    spec = importlib.util.spec_from_file_location("group_nickname_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'synthetic.sqlite'}")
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
            conn.exec_driver_sql(
                "CREATE TABLE child (group_id INTEGER, user_id INTEGER, "
                "FOREIGN KEY(group_id,user_id) REFERENCES "
                "yawn_core_usergroup(group_id,user_id) ON DELETE CASCADE)"
            )
            conn.exec_driver_sql("INSERT INTO yawn_core_usergroup VALUES(1,2,25)")
            conn.exec_driver_sql("INSERT INTO child VALUES(1,2)")
            migration.upgrade()
            view = "SELECT * FROM yawn_core_usergroup"
            assert conn.exec_driver_sql(view).all() == [(1, 2, 25, None)]
            conn.exec_driver_sql(
                "UPDATE yawn_core_usergroup SET group_affinity_nickname='小竹'"
            )
            with pytest.raises(RuntimeError, match="不能直接回退"):
                migration.downgrade()
            assert conn.exec_driver_sql(view).all() == [(1, 2, 25, "小竹")]
            conn.exec_driver_sql(
                "UPDATE yawn_core_usergroup SET group_affinity_nickname=NULL"
            )
            migration.downgrade()
            assert conn.exec_driver_sql(view).all() == [(1, 2, 25)]
            assert conn.exec_driver_sql("SELECT * FROM child").all() == [(1, 2)]
            migration.upgrade()
            assert conn.exec_driver_sql(view).all() == [(1, 2, 25, None)]
    finally:
        engine.dispose()
