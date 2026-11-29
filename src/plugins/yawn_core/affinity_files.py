"""好感个人文件的路径。

每人一个 JSON，按平台分子目录：``users/<platform>/<平台内 ID>.json``。
未设置 ``AFFINITY_DATA_DIR`` 时根目录是 ``data/affinity``。存量文件在
``users/<QQ>.json``，由迁移挪到 ``users/qq/``。
"""

from __future__ import annotations

import os
from pathlib import Path


def affinity_root() -> Path:
    raw = os.environ.get("AFFINITY_DATA_DIR", "").strip()
    return Path(raw) if raw else Path("data") / "affinity"


def _id_filename(path: Path) -> bool:
    if path.suffix != ".json" or not path.is_file():
        return False
    body = path.stem.removeprefix("-")
    return bool(body) and body.isdigit()


def relocate_affinity_user_files(*, forward: bool) -> tuple[str, ...]:
    """在 ``users/<id>.json`` 与 ``users/qq/<id>.json`` 之间移动文件。

    目标已存在时留下源文件，不覆盖。返回实际移动的文件名。
    """

    root = affinity_root() / "users"
    qq_dir = root / "qq"
    moved: list[str] = []
    if forward:
        if not root.is_dir():
            return ()
        qq_dir.mkdir(parents=True, exist_ok=True)
        sources = sorted(path for path in root.glob("*.json") if _id_filename(path))
    else:
        if not qq_dir.is_dir():
            return ()
        sources = sorted(path for path in qq_dir.glob("*.json") if _id_filename(path))
    for path in sources:
        dest = (qq_dir if forward else root) / path.name
        if dest.exists():
            continue
        path.replace(dest)
        moved.append(path.name)
    return tuple(moved)
