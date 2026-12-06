# ruff: noqa: ANN001, C901, E501, PLR0912, PLR2004
"""身份表迁移：平台回填、好感路径、upgrade/downgrade 条数。

演练用的 SQLite 按迁移前的 schema 现造，不依赖生产库副本。``nb orm downgrade``
到单个父修订时会按它的祖先重写 ``data/nonebot_plugin_orm/migrations``，
因此所有命令只在临时项目副本中运行。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import nonebot
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if nonebot.get_plugin("yawn_core") is None:
    nonebot.load_from_toml(str(PROJECT_ROOT / "pyproject.toml"))

from src.plugins.yawn_core.affinity_files import (
    relocate_affinity_user_files,
)
from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.identity import (
    ensure_group,
    ensure_user,
    group_identity,
    user_identity,
)
from src.plugins.yawn_core.platform import (
    ChatIdentity,
    IdentityKind,
    Platform,
)
from src.plugins.yawn_core.superuser import (
    is_superuser,
    qq_superuser_ids,
    superuser_numeric_ids,
)

MIGRATIONS = PROJECT_ROOT / "data/nonebot_plugin_orm/migrations"
IDENTITY_REVISION = "c4a1d3e5b7f9"
PARENT = "f6b8d0a2c4e6"
MAX_ID = 9223372036854775807
AFFECTED = (
    "yawn_core_affinityevent",
    "yawn_core_agentaudit",
    "yawn_core_agentbotbond",
    "yawn_core_agentmediaasset",
    "yawn_core_agentmediacache",
    "yawn_core_agentmemory",
    "yawn_core_agentprivacy",
    "yawn_core_agentrelation",
    "yawn_core_agentscheduledtask",
    "yawn_core_botgroup",
    "yawn_core_botuser",
    "yawn_core_chatsession",
    "yawn_core_checkinrecord",
    "yawn_core_checkinuser",
    "yawn_core_friendrequest",
    "yawn_core_globaluserfeature",
    "yawn_core_groupagentconfig",
    "yawn_core_groupagentmessage",
    "yawn_core_groupfeature",
    "yawn_core_guestgroupaccess",
    "yawn_core_scheduledreminder",
    "yawn_core_userfeature",
    "yawn_core_usergroup",
)
ID_FILES = (
    "1.json",
    "100.json",
    "10001.json",
    "9223372036854775807.json",
    "-5.json",
)


def test_superusers_are_qualified_by_platform(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.plugins.yawn_core.superuser.superuser_ids",
        lambda: frozenset({"10030", "qq:10031", "telegram:10030", "telegram:-100"}),
    )

    assert is_superuser(10030)
    assert is_superuser("10031")
    assert is_superuser(10030, platform=Platform.QQ)
    assert not is_superuser(10031, platform="telegram")
    assert is_superuser(10030, platform="telegram")
    assert not is_superuser(999, platform=Platform.TELEGRAM)
    assert not is_superuser(-100)
    assert is_superuser("-100", platform=Platform.TELEGRAM)
    assert is_superuser(-100, platform="telegram")
    assert qq_superuser_ids() == frozenset({"10030", "10031"})
    assert superuser_numeric_ids() == (10030, 10031)


def test_affinity_files_move_between_legacy_and_qq_directories(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    users = tmp_path / "users"
    users.mkdir()
    (users / "100.json").write_text("{}", encoding="utf-8")
    (users / "notes.json").write_text("{}", encoding="utf-8")
    (users / "qq").mkdir()
    (users / "qq" / "7.json").write_text('{"keep":1}', encoding="utf-8")
    (users / "7.json").write_text('{"new":1}', encoding="utf-8")

    assert relocate_affinity_user_files(forward=True) == ("100.json",)
    assert not (users / "100.json").exists()
    assert json.loads((users / "qq" / "100.json").read_text(encoding="utf-8")) == {}
    assert (users / "notes.json").is_file()
    assert json.loads((users / "qq" / "7.json").read_text(encoding="utf-8")) == {
        "keep": 1
    }
    assert (users / "7.json").is_file()

    assert relocate_affinity_user_files(forward=False) == ("100.json",)
    assert (users / "100.json").is_file()
    assert not (users / "qq" / "100.json").exists()
    assert (users / "qq" / "7.json").is_file()


def test_same_platform_id_is_a_different_user_per_platform() -> None:
    async def scene() -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync: BotUser.metadata.create_all(
                    sync, tables=[BotUser.__table__, BotGroup.__table__]
                )
            )
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            session.add(BotUser(user_id=100, nickname="qq"))
            await session.flush()
            qq_user = await session.get(BotUser, 100)
            telegram = await ensure_user(
                session,
                ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, "100"),
            )
            qq_group = await ensure_group(
                session,
                ChatIdentity(Platform.QQ, IdentityKind.GROUP, "100"),
            )
            telegram_group = await ensure_group(
                session,
                ChatIdentity(Platform.TELEGRAM, IdentityKind.GROUP, "-10042"),
            )
            assert qq_user is not None
            assert qq_user.platform == "qq" and qq_user.platform_id == "100"
            assert user_identity(qq_user) == ChatIdentity(
                Platform.QQ, IdentityKind.USER, "100"
            )
            assert telegram.user_id < 0
            assert telegram.platform == "telegram" and telegram.platform_id == "100"
            assert telegram.user_id != qq_user.user_id
            assert await session.get(BotUser, 100) is qq_user
            assert group_identity(qq_group).kind is IdentityKind.GROUP
            assert qq_group.group_id == 100
            assert telegram_group.group_id < 0
            assert telegram_group.platform_id == "-10042"
            again = await ensure_user(
                session,
                ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, "100"),
            )
            assert again.user_id == telegram.user_id
        await engine.dispose()

    asyncio.run(scene())


def _nb(
    db: Path, affinity: Path, *args: str, before_identity: bool = False
) -> subprocess.CompletedProcess[str]:
    # nb orm may rewrite migration files even for a targeted upgrade. Always
    # reload pristine sources in the disposable checkout, never in the worktree.
    project = db.parent / "project"
    migrations = project / MIGRATIONS.relative_to(PROJECT_ROOT)
    shutil.rmtree(migrations, ignore_errors=True)
    shutil.copytree(MIGRATIONS, migrations)
    if before_identity:
        scripts = ScriptDirectory(
            str(migrations),
            version_locations=sorted({str(f.parent) for f in migrations.rglob("*.py")}),
        )
        for revision in list(
            scripts.iterate_revisions("heads", IDENTITY_REVISION, inclusive=True)
        ):
            Path(revision.path).unlink()

    env = os.environ.copy()
    env["PATH"] = (
        f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', os.defpath)}"
    )
    env["SQLALCHEMY_DATABASE_URL"] = f"sqlite+aiosqlite:///{db}"
    env["LOCALSTORE_USE_CWD"] = "true"
    env["AFFINITY_DATA_DIR"] = str(affinity)
    env["ENVIRONMENT"] = "prod"
    return subprocess.run(
        [str(Path(sys.executable).with_name("nb")), "orm", *args],
        check=False,
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
    )


def _require_ok(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stdout + "\n" + result.stderr


def _counts(db: Path) -> dict[str, int]:
    con = sqlite3.connect(db)
    try:
        return {
            name: con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in AFFECTED
        }
    finally:
        con.close()


def _seed(db: Path, affinity: Path) -> None:
    users = affinity / "users"
    users.mkdir(parents=True)
    for name in ID_FILES:
        (users / name).write_text(json.dumps({"name": name}), encoding="utf-8")
    (users / "notes.json").write_text("{}", encoding="utf-8")

    con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.executemany(
            "INSERT INTO yawn_core_botuser (user_id, nickname, affinity) VALUES (?, ?, 0)",
            [(user_id, f"u{user_id}") for user_id in (1, 100, 10001, MAX_ID, -5)],
        )
        con.executemany(
            "INSERT INTO yawn_core_botgroup (group_id, group_name) VALUES (?, ?)",
            [(group_id, f"g{group_id}") for group_id in (1, 100, 888_888_888, MAX_ID)],
        )
        con.executemany(
            "INSERT INTO yawn_core_usergroup "
            "(group_id, user_id, group_affinity, exp, coins, is_active, role) "
            "VALUES (?, ?, 0, 0, 0, 1, 'member')",
            [(1, 1), (100, 100), (MAX_ID, MAX_ID), (888_888_888, 100)],
        )
        con.execute(
            "INSERT INTO yawn_core_globaluserfeature (user_id, feature, enabled) "
            "VALUES (10001, 'ai_chat', 1)"
        )
        con.execute(
            "INSERT INTO yawn_core_groupfeature (group_id, feature, enabled) "
            "VALUES (100, 'checkin', 0)"
        )
        con.execute(
            "INSERT INTO yawn_core_userfeature (group_id, user_id, feature, enabled) "
            "VALUES (100, 100, 'checkin', 1)"
        )
        con.execute(
            "INSERT INTO yawn_core_checkinuser "
            "(group_id, user_id, total_days, streak_days, points) "
            "VALUES (1, 1, 3, 2, 10)"
        )
        con.execute(
            "INSERT INTO yawn_core_checkinrecord "
            "(group_id, user_id, checkin_date, reward) "
            "VALUES (1, 1, '2020-01-01', 5)"
        )
        con.execute(
            "INSERT INTO yawn_core_affinityevent "
            "(user_id, group_id, source, delta, balance_after, note, day) "
            "VALUES (10001, NULL, 'manual', 1, 1, '', '2020-01-01')"
        )
        con.execute(
            "INSERT INTO yawn_core_affinityevent "
            "(user_id, group_id, source, delta, balance_after, note, day) "
            "VALUES (100, 100, 'checkin', 2, 2, '群', '2020-01-02')"
        )
        con.execute(
            "INSERT INTO yawn_core_chatsession "
            "(user_id, group_id, title, created_at, is_deleted) "
            "VALUES (10001, NULL, '私聊', '2020-01-01 00:00:00', 0)"
        )
        con.execute(
            "INSERT INTO yawn_core_chatsession "
            "(user_id, group_id, title, created_at, is_deleted) "
            "VALUES (100, 100, '群', '2020-01-01 00:00:00', 0)"
        )
        con.execute(
            "INSERT INTO yawn_core_friendrequest (user_id, flag, status) "
            "VALUES (10001, 'flag', 'pending')"
        )
        con.execute("INSERT INTO yawn_core_guestgroupaccess (group_id) VALUES (100)")
        con.execute("INSERT INTO yawn_core_guestgroupaccess (group_id) VALUES (1)")
        con.execute(
            "INSERT INTO yawn_core_scheduledreminder "
            "(group_id, creator_user_id, name, target_type, message_segments, "
            "enabled, target_user_id) "
            "VALUES (100, 100, '早', 'private', '[]', 1, 100)"
        )
        for table in (
            "yawn_core_groupagentconfig",
            "yawn_core_groupagentmessage",
            "yawn_core_agentaudit",
            "yawn_core_agentbotbond",
            "yawn_core_agentmemory",
            "yawn_core_agentrelation",
            "yawn_core_agentprivacy",
            "yawn_core_agentscheduledtask",
            "yawn_core_agentmediaasset",
            "yawn_core_agentmediacache",
        ):
            _insert_minimal(con, table)
        con.execute(
            "INSERT INTO yawn_core_agentmemory "
            "(scope, group_id, subject_user_id, memory_type, memory_key, content, "
            "evidence_message_ids, salience, confidence, visibility, source_kind, "
            "related_user_ids) VALUES "
            "('private', NULL, 10001, 'private_fact', 'solo', '私聊', '[]', "
            "0.5, 0.5, 'private', 'manual', '[10001]')"
        )
        con.commit()
    finally:
        con.close()


def _insert_minimal(con: sqlite3.Connection, table: str) -> None:
    columns = con.execute(f"PRAGMA table_info({table})").fetchall()
    names: list[str] = []
    values: list[object] = []
    for _cid, name, typ, notnull, default, pk in columns:
        if default is not None or (name == "id" and pk):
            continue
        if not notnull and not pk:
            continue
        kind = typ.upper()
        if name in {
            "user_id",
            "subject_user_id",
            "object_user_id",
            "actor_user_id",
            "creator_user_id",
            "target_user_id",
            "updated_by",
            "cancelled_by",
        }:
            value: object = 100
        elif name == "group_id":
            value = 100
        elif name == "bot_id":
            value = 42
        elif name == "message_id":
            value = 7
        elif "JSON" in kind:
            value = "[]"
        elif "INT" in kind or "BOOL" in kind:
            value = 0
        elif "FLOAT" in kind or "REAL" in kind:
            value = 0.0
        elif kind == "DATE":
            value = "2020-01-01"
        elif "DATE" in kind or "TIME" in kind:
            value = "2020-01-01 00:00:00"
        else:
            value = "x"
        names.append(name)
        values.append(value)
    placeholders = ", ".join("?" for _ in names)
    con.execute(
        f"INSERT INTO {table} ({', '.join(names)}) VALUES ({placeholders})",
        values,
    )


def _identities(db: Path, table: str, id_column: str) -> list[tuple[int, str, str]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(
            f"SELECT {id_column}, platform, platform_id FROM {table} ORDER BY {id_column}"
        ).fetchall()
    finally:
        con.close()


def _columns(db: Path, table: str) -> list[str]:
    con = sqlite3.connect(db)
    try:
        return [row[1] for row in con.execute(f"PRAGMA table_info({table})")]
    finally:
        con.close()


def _assert_user_only_refusal(db: Path, affinity: Path) -> None:
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO yawn_core_botuser "
        "(user_id, nickname, affinity, platform, platform_id) "
        "VALUES (-1, 'tg', 0, 'telegram', '100')"
    )
    con.commit()
    con.close()
    refused = _nb(db, affinity, "downgrade", PARENT)
    assert "不能回退这条迁移" in refused.stderr
    assert "platform" in _columns(db, "yawn_core_botuser")
    con = sqlite3.connect(db)
    con.execute("DELETE FROM yawn_core_botuser WHERE platform != 'qq'")
    con.commit()
    con.close()


def _assert_group_only_refusal(db: Path, affinity: Path) -> None:
    """只有群包含 Telegram 身份时也必须在任何 DDL 之前拒绝回退。"""
    with closing(sqlite3.connect(db)) as con:
        con.execute(
            "INSERT INTO yawn_core_botgroup (group_id, platform, platform_id) "
            "VALUES (-1, 'telegram', '-100')"
        )
        con.commit()
        schema_sql = (
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        )
        revision_sql = "SELECT version_num FROM alembic_version ORDER BY version_num"
        schema = con.execute(schema_sql).fetchall()
        revisions = con.execute(revision_sql).fetchall()
        assert ("c4a1d3e5b7f9",) in revisions

        refused = _nb(db, affinity, "downgrade", PARENT)
        # nb orm 可能在输出错误后仍以 0 退出；以具体拒绝原因和库状态为准。
        assert "yawn_core_botgroup 含有非 QQ 身份" in refused.stderr
        assert con.execute(schema_sql).fetchall() == schema
        assert con.execute(revision_sql).fetchall() == revisions
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        assert _legacy_names(affinity) == ["notes.json"]
        assert _qq_names(affinity) == sorted(ID_FILES)
        con.execute("DELETE FROM yawn_core_botgroup WHERE group_id = -1")
        con.commit()


def _legacy_names(affinity: Path) -> list[str]:
    return sorted(path.name for path in (affinity / "users").glob("*.json"))


def _qq_names(affinity: Path) -> list[str]:
    qq_dir = affinity / "users" / "qq"
    if not qq_dir.is_dir():
        return []
    return sorted(path.name for path in qq_dir.glob("*.json"))


def _offline_snapshot(db: Path, affinity: Path, directory: Path) -> tuple[Path, Path]:
    """Copy the synthetic DB using SQLite backup, plus independent affinity files."""
    directory.mkdir()
    snapshot = directory / "snapshot.db"
    users = directory / "users"
    with (
        closing(sqlite3.connect(db)) as source,
        closing(sqlite3.connect(snapshot)) as destination,
    ):
        source.backup(destination)
    shutil.copytree(affinity / "users", users)
    return snapshot, users


def _assert_offline_report(
    phase: str, before: tuple[Path, Path], after: tuple[Path, Path]
) -> None:
    baseline, original_users = before
    candidate, phase_users = after
    result = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "tools" / "check_m0_rehearsal.py"),
            phase,
            str(baseline),
            str(candidate),
            "--affinity",
            str(original_users),
            str(phase_users),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    _require_ok(result)
    assert result.stdout == f"PASS: {phase} snapshot database and affinity checks\n"


def test_identity_migration_round_trip_preserves_row_counts(tmp_path: Path) -> None:
    db = tmp_path / "rehearsal.sqlite3"
    affinity = tmp_path / "affinity"
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy(PROJECT_ROOT / "pyproject.toml", project)
    for name in ("src", "sandbox"):
        shutil.copytree(PROJECT_ROOT / name, project / name)

    _require_ok(_nb(db, affinity, "upgrade", "heads", before_identity=True))
    _seed(db, affinity)
    baseline = _offline_snapshot(db, affinity, tmp_path / "before")
    before = _counts(db)
    assert before["yawn_core_botuser"] == 5
    assert before["yawn_core_botgroup"] == 4
    assert before["yawn_core_usergroup"] == 4
    assert before["yawn_core_chatsession"] == 2
    assert before["yawn_core_agentmemory"] == 2
    assert _legacy_names(affinity) == sorted([*ID_FILES, "notes.json"])

    _require_ok(_nb(db, affinity, "upgrade", IDENTITY_REVISION))
    assert _counts(db) == before
    assert _columns(db, "yawn_core_botuser")[-2:] == ["platform", "platform_id"]
    users = _identities(db, "yawn_core_botuser", "user_id")
    groups = _identities(db, "yawn_core_botgroup", "group_id")
    assert [(row[0], row[1], row[2]) for row in users] == [
        (user_id, "qq", str(user_id)) for user_id in (-5, 1, 100, 10001, MAX_ID)
    ]
    assert [row[0] for row in groups] == [1, 100, 888_888_888, MAX_ID]
    assert all(row[1] == "qq" and row[2] == str(row[0]) for row in groups)
    assert _legacy_names(affinity) == ["notes.json"]
    assert _qq_names(affinity) == sorted(ID_FILES)
    _assert_offline_report(
        "upgraded", baseline, _offline_snapshot(db, affinity, tmp_path / "upgraded")
    )

    _assert_user_only_refusal(db, affinity)
    assert _counts(db) == before

    _assert_group_only_refusal(db, affinity)
    downgraded_cmd = _nb(db, affinity, "downgrade", PARENT)
    _require_ok(downgraded_cmd)
    downgraded = _counts(db)
    assert downgraded == before
    assert "platform" not in _columns(db, "yawn_core_botuser")
    assert "platform" not in _columns(db, "yawn_core_botgroup")
    assert _legacy_names(affinity) == sorted([*ID_FILES, "notes.json"])
    assert _qq_names(affinity) == []
    _assert_offline_report(
        "downgraded", baseline, _offline_snapshot(db, affinity, tmp_path / "downgraded")
    )

    _require_ok(_nb(db, affinity, "upgrade", IDENTITY_REVISION))
    assert _counts(db) == before
    assert _identities(db, "yawn_core_botuser", "user_id") == users
    assert _qq_names(affinity) == sorted(ID_FILES)
    _assert_offline_report(
        "reupgraded", baseline, _offline_snapshot(db, affinity, tmp_path / "reupgraded")
    )
