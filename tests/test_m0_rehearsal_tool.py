"""Exercise the actual offline CLI with disposable, synthetic SQLite files only."""

from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/check_m0_rehearsal.py"
SENSITIVE = "private-example-749327"
USER_ID = 876543210


def _seed(db: Path, *, upgraded: bool) -> None:
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num TEXT)")
        conn.execute(
            "INSERT INTO alembic_version VALUES (?)",
            ("c4a1d3e5b7f9" if upgraded else "f6b8d0a2c4e6",),
        )
        for table, key in (("botuser", "user_id"), ("botgroup", "group_id")):
            extra = ", platform TEXT, platform_id TEXT" if upgraded else ""
            conn.execute(
                f"CREATE TABLE yawn_core_{table} ({key} INTEGER PRIMARY KEY{extra})"
            )
            conn.execute(
                f"INSERT INTO yawn_core_{table} ({key}) VALUES (?)", (USER_ID,)
            )
            if upgraded:
                conn.execute(
                    f"UPDATE yawn_core_{table} SET platform='qq',"
                    f"platform_id=CAST({key} AS TEXT)"
                )
        for table, columns in (
            (
                "checkinuser",
                "group_id INTEGER, user_id INTEGER, PRIMARY KEY(group_id, user_id)",
            ),
            ("checkinrecord", "id INTEGER PRIMARY KEY"),
            (
                "groupfeature",
                "group_id INTEGER, feature TEXT, PRIMARY KEY(group_id, feature)",
            ),
            (
                "userfeature",
                "group_id INTEGER, user_id INTEGER, feature TEXT, "
                "PRIMARY KEY(group_id, user_id, feature)",
            ),
            ("scheduledreminder", "id INTEGER PRIMARY KEY"),
        ):
            conn.execute(f"CREATE TABLE yawn_core_{table} ({columns})")
        conn.execute("INSERT INTO yawn_core_checkinuser VALUES (1, 2)")
        conn.execute("INSERT INTO yawn_core_checkinrecord VALUES (1)")
        conn.execute("INSERT INTO yawn_core_groupfeature VALUES (1, ?)", (SENSITIVE,))
        conn.execute("INSERT INTO yawn_core_userfeature VALUES (1, 2, ?)", (SENSITIVE,))
        conn.execute("INSERT INTO yawn_core_scheduledreminder VALUES (1)")
        conn.execute(
            "CREATE TABLE yawn_core_usergroup "
            "(group_id INTEGER, user_id INTEGER REFERENCES yawn_core_botuser(user_id), "
            "PRIMARY KEY(group_id, user_id))"
        )
        conn.execute(
            "INSERT INTO yawn_core_usergroup VALUES (?, ?)", (USER_ID, USER_ID)
        )
        conn.commit()


def _run(
    phase: str, baseline: Path, candidate: Path, *options: str
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, str(TOOL), phase, str(baseline), str(candidate), *options],
        capture_output=True,
        text=True,
        check=False,
    )
    output = result.stdout + result.stderr
    assert SENSITIVE not in output
    assert str(USER_ID) not in output
    assert str(baseline.parent) not in output
    return result


@pytest.mark.parametrize("phase", ["upgraded", "downgraded", "reupgraded"])
def test_closed_snapshots_pass_unchanged(tmp_path: Path, phase: str) -> None:
    # URI syntax in a real filename must never become connection parameters.
    baseline = tmp_path / f"{SENSITIVE} #%25.db"
    candidate = tmp_path / "phase.db"
    _seed(baseline, upgraded=False)
    _seed(candidate, upgraded=phase != "downgraded")
    paths = (baseline, candidate)
    before = [hashlib.sha256(path.read_bytes()).digest() for path in paths]
    result = _run(phase, baseline, candidate)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"PASS: {phase} snapshot database checks only\n"
    assert set(tmp_path.iterdir()) == set(paths)
    assert before == [hashlib.sha256(path.read_bytes()).digest() for path in paths]


@pytest.mark.parametrize(
    ("sql", "check"),
    [
        ("UPDATE yawn_core_botuser SET platform_id=NULL", "QQ mapping"),
        ("UPDATE yawn_core_botgroup SET platform='telegram'", "QQ mapping"),
        (
            "UPDATE yawn_core_botgroup SET group_id=12345, platform_id='12345'",
            "preserved identity IDs",
        ),
        ("DELETE FROM yawn_core_scheduledreminder", "row count"),
        ("INSERT INTO yawn_core_usergroup VALUES (1, 99)", "foreign keys"),
        ("UPDATE yawn_core_usergroup SET group_id=42", "preserved row keys"),
        ("UPDATE yawn_core_checkinuser SET user_id=42", "preserved row keys"),
        (
            "UPDATE yawn_core_userfeature SET feature=upper(feature)",
            "preserved row keys",
        ),
        ("UPDATE yawn_core_scheduledreminder SET id=42", "preserved row keys"),
        (
            "DROP TABLE yawn_core_checkinuser; "
            "CREATE TABLE yawn_core_checkinuser (group_id INTEGER, user_id INTEGER)",
            "primary key",
        ),
        ("DELETE FROM alembic_version", "revision"),
        ("ALTER TABLE yawn_core_botgroup DROP COLUMN platform_id", "platform columns"),
        ("DROP TABLE yawn_core_userfeature", "required tables"),
    ],
)
def test_damaged_upgrade_fails(tmp_path: Path, sql: str, check: str) -> None:
    baseline, candidate = tmp_path / "before", tmp_path / SENSITIVE
    _seed(baseline, upgraded=False)
    _seed(candidate, upgraded=True)
    with closing(sqlite3.connect(candidate)) as conn:
        conn.executescript(sql)
        conn.commit()
    result = _run("upgraded", baseline, candidate)
    assert result.returncode != 0
    assert check in result.stderr


def test_unsafe_inputs_fail_closed(tmp_path: Path) -> None:
    baseline, candidate = tmp_path / SENSITIVE, tmp_path / "candidate"
    _seed(baseline, upgraded=False)
    assert _run(SENSITIVE, baseline, candidate).returncode != 0
    assert _run("downgraded", baseline, baseline).returncode != 0
    assert _run("upgraded", baseline, candidate).returncode != 0
    assert not candidate.exists()
    candidate.write_bytes(b"not a sqlite database: " + SENSITIVE.encode())
    assert _run("upgraded", baseline, candidate).returncode != 0
    candidate.unlink()
    _seed(candidate, upgraded=True)
    for suffix in ("-journal", "-wal", "-shm"):
        marker = candidate.with_name(candidate.name + suffix)
        marker.touch()
        assert "sidecar" in _run("upgraded", baseline, candidate).stderr
        marker.unlink()


@pytest.mark.parametrize("phase", ["upgraded", "downgraded", "reupgraded"])
def test_affinity_phase_preserves_independent_files(tmp_path: Path, phase: str) -> None:
    baseline, candidate = tmp_path / "before.db", tmp_path / "after.db"
    before, after = tmp_path / "before" / "users", tmp_path / "after" / "users"
    product = after if phase == "downgraded" else after / "qq"
    _seed(baseline, upgraded=False)
    _seed(candidate, upgraded=phase != "downgraded")
    before.mkdir(parents=True)
    product.mkdir(parents=True)
    file_name = f"{USER_ID}.json"
    original, observed = before / file_name, product / file_name
    original.write_text(SENSITIVE)
    observed.write_text(SENSITIVE)
    options = ("--affinity", str(before), str(after))
    result = _run(phase, baseline, candidate, *options)
    assert result.returncode == 0, result.stderr
    assert "database and affinity checks" in result.stdout
    assert original.read_text() == observed.read_text() == SENSITIVE


@pytest.mark.parametrize(
    "problem", ["changed", "missing", "leftover", "link", "hardlink"]
)
def test_affinity_verifier_rejects_unsafe_or_incomplete_snapshot(
    tmp_path: Path, problem: str
) -> None:
    baseline, candidate = tmp_path / "before.db", tmp_path / "after.db"
    before, after = tmp_path / "before" / "users", tmp_path / "after" / "users"
    product = after / "qq"
    _seed(baseline, upgraded=False)
    _seed(candidate, upgraded=True)
    before.mkdir(parents=True)
    product.mkdir(parents=True)
    file_name = f"{USER_ID}.json"
    original, observed = before / file_name, product / file_name
    original.write_text(SENSITIVE)
    if problem == "link":
        observed.symlink_to(original)
    elif problem == "hardlink":
        observed.hardlink_to(original)
    elif problem != "missing":
        observed.write_text("changed" if problem == "changed" else SENSITIVE)
    if problem == "leftover":
        (after / file_name).write_text(SENSITIVE)
    result = _run(
        "upgraded", baseline, candidate, "--affinity", str(before), str(after)
    )
    assert result.returncode == 1
    assert "affinity:" in result.stderr
    assert original.read_text() == SENSITIVE
