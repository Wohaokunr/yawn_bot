"""Read-only checks for closed, isolated M0 rehearsal snapshots."""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import NoReturn

IDENTITIES = (("yawn_core_botuser", "user_id"), ("yawn_core_botgroup", "group_id"))
KEYS_BY_TABLE = {
    **{table: (key,) for table, key in IDENTITIES},
    "yawn_core_usergroup": ("group_id", "user_id"),
    "yawn_core_checkinuser": ("group_id", "user_id"),
    "yawn_core_checkinrecord": ("id",),
    "yawn_core_groupfeature": ("group_id", "feature"),
    "yawn_core_userfeature": ("group_id", "user_id", "feature"),
    "yawn_core_scheduledreminder": ("id",),
}
_IDENTITY_TABLES = frozenset(table for table, _ in IDENTITIES)
PARENT, M0 = "f6b8d0a2c4e6", "c4a1d3e5b7f9"


class VerificationError(Exception):
    """Only constant labels controlled by this program may be reported."""


def _require(condition: bool, label: str) -> None:  # noqa: FBT001
    if not condition:
        raise VerificationError(label)


def _uri(path: Path) -> str:
    _require(path.is_file() and not path.is_symlink(), "not an isolated regular file")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        _require(
            not sidecar.exists() and not sidecar.is_symlink(),
            "SQLite sidecar present; use a closed, consistent backup",
        )
    return path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"


def _check_copy(conn: sqlite3.Connection, db: str, *, upgraded: bool) -> None:
    def require(ok: bool, check: str) -> None:  # noqa: FBT001
        _require(ok, f"{db}: {check}")

    require(
        conn.execute(f"PRAGMA {db}.integrity_check(1)").fetchall() == [("ok",)],
        "integrity",
    )
    require(
        conn.execute(f"PRAGMA {db}.foreign_key_check").fetchone() is None,
        "foreign keys (requires a clean baseline)",
    )
    tables = dict(conn.execute(f"SELECT name, type FROM {db}.sqlite_schema"))
    require(
        all(tables.get(t) == "table" for t in (*KEYS_BY_TABLE, "alembic_version")),
        "required tables",
    )
    revisions = {
        r[0] for r in conn.execute(f"SELECT version_num FROM {db}.alembic_version")
    }
    expected, obsolete = (M0, PARENT) if upgraded else (PARENT, M0)
    require(expected in revisions and obsolete not in revisions, "M0 revision")
    for table, keys in KEYS_BY_TABLE.items():
        columns = {
            row[1]: row for row in conn.execute(f"PRAGMA {db}.table_info({table})")
        }
        require(
            {name: info[5] for name, info in columns.items() if info[5]}
            == {name: i for i, name in enumerate(keys, 1)},
            f"{table}: primary key",
        )
        if table not in _IDENTITY_TABLES:
            continue
        (key,) = keys
        fields = {"platform", "platform_id"}
        require(
            fields.intersection(columns) == (fields if upgraded else set()),
            f"{table}: platform columns",
        )
        if upgraded:
            bad = conn.execute(
                f"SELECT 1 FROM {db}.{table} WHERE platform COLLATE BINARY IS NOT 'qq' "
                f"OR typeof(platform_id) != 'text' "
                f"OR platform_id COLLATE BINARY IS NOT CAST({key} AS TEXT) LIMIT 1"
            )
            require(bad.fetchone() is None, f"{table}: QQ mapping")


def verify(baseline: Path, candidate: Path, *, upgraded: bool) -> None:
    baseline_uri, candidate_uri = _uri(baseline), _uri(candidate)
    _require(not baseline.samefile(candidate), "snapshots must be distinct files")
    with closing(sqlite3.connect(":memory:", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("ATTACH DATABASE ? AS baseline", (baseline_uri,))
        conn.execute("ATTACH DATABASE ? AS candidate", (candidate_uri,))
        conn.execute("PRAGMA query_only=ON")
        _check_copy(conn, "baseline", upgraded=False)
        _check_copy(conn, "candidate", upgraded=upgraded)
        for table, keys in KEYS_BY_TABLE.items():
            counts = conn.execute(
                f"SELECT (SELECT count(*) FROM baseline.{table}) "
                f"= (SELECT count(*) FROM candidate.{table})"
            ).fetchone()
            _require(bool(counts[0]), f"{table}: row count")
            # With unique keys and matching counts, containment proves both
            # snapshots retain the same rows by key, even for composite keys.
            match = " AND ".join(
                f'new."{key}" COLLATE BINARY = old."{key}" '
                f'AND typeof(new."{key}") = typeof(old."{key}")'
                for key in keys
            )
            missing = conn.execute(
                f"SELECT 1 FROM baseline.{table} AS old WHERE NOT EXISTS "
                f"(SELECT 1 FROM candidate.{table} AS new WHERE {match}) LIMIT 1"
            )
            label = (
                "preserved identity IDs"
                if table in _IDENTITY_TABLES
                else "preserved row keys"
            )
            _require(missing.fetchone() is None, f"{table}: {label}")


def _isolated_dir(path: Path) -> Path:
    absolute = path.absolute()
    _require(
        absolute.is_dir() and absolute.resolve(strict=True) == absolute,
        "affinity: expected a real directory without symlinks",
    )
    return absolute


def _affinity_files(path: Path) -> dict[str, Path]:
    files = {}
    for item in path.iterdir():
        if item.suffix != ".json" or not item.stem.removeprefix("-").isdigit():
            continue
        _require(
            item.is_file() and not item.is_symlink(),
            "affinity: expected regular ID files without symlinks",
        )
        files[item.name] = item
    return files


def _affinity_digest(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(64 * 1024), b""):
            digest.update(block)
    return digest.digest()


def _affinity_layout(root: Path) -> tuple[dict[str, Path], dict[str, Path]]:
    legacy = _affinity_files(root)
    qq = root / "qq"
    if not qq.exists() and not qq.is_symlink():
        return legacy, {}
    return legacy, _affinity_files(_isolated_dir(qq))


def verify_affinity(baseline: Path, candidate: Path, *, upgraded: bool) -> None:
    """Compare only the numeric QQ JSON files touched by M0; do not parse them."""
    before, after = _isolated_dir(baseline), _isolated_dir(candidate)
    _require(
        not before.samefile(after)
        and before not in after.parents
        and after not in before.parents,
        "affinity: snapshots must be separate directories",
    )
    baseline_legacy, baseline_qq = _affinity_layout(before)
    _require(not baseline_qq, "affinity: baseline has already moved QQ files")
    phase_legacy, phase_qq = _affinity_layout(after)
    expected, unexpected = (
        (phase_qq, phase_legacy) if upgraded else (phase_legacy, phase_qq)
    )
    _require(not unexpected, "affinity: QQ files remain in the wrong directory")
    _require(baseline_legacy.keys() == expected.keys(), "affinity: file set differs")
    for name, original in baseline_legacy.items():
        proposed = expected[name]
        _require(
            not original.samefile(proposed),
            "affinity: files must be independent copies",
        )
        _require(
            _affinity_digest(original) == _affinity_digest(proposed),
            "affinity: file contents differ",
        )


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # noqa: ARG002
        # argparse otherwise echoes unrecognised arguments (possibly private paths).
        self.exit(2, "Invalid arguments; use --help for the expected syntax.\n")


def main() -> int:
    parser = _Parser(description=__doc__)
    parser.add_argument("phase", choices=("upgraded", "downgraded", "reupgraded"))
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--affinity",
        nargs=2,
        type=Path,
        metavar=("BEFORE_USERS", "PHASE_USERS"),
        help="also compare matching isolated affinity users directories",
    )
    args = parser.parse_args()
    upgraded = args.phase != "downgraded"
    try:
        verify(args.baseline, args.candidate, upgraded=upgraded)
        if args.affinity is not None:
            try:
                verify_affinity(*args.affinity, upgraded=upgraded)
            except OSError:
                sys.stderr.write("FAIL: could not read the affinity snapshots\n")
                return 1
    except VerificationError as exc:
        sys.stderr.write(f"FAIL: {exc}\n")
        return 1
    except (OSError, sqlite3.Error):
        # SQLite diagnostics and filenames may contain IDs or operator metadata.
        sys.stderr.write("FAIL: could not read and check the SQLite snapshots\n")
        return 1
    scope = "database and affinity checks" if args.affinity else "database checks only"
    sys.stdout.write(f"PASS: {args.phase} snapshot {scope}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
