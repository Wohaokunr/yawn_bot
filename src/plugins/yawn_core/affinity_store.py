# ruff: noqa: E501, TC003
"""好感玩法的个人数据：背包、专属称呼、每日任务、礼物、升级记录、护盾、问候标记。

每人一个 JSON 文件（``data/affinity/users/qq/<QQ>.json``，目录可用
``AFFINITY_DATA_DIR`` 改）。平台内 ID 相同的另一个平台用自己的子目录，避免和 QQ
撞文件。读-改-写在进程内一把锁里完成，写入走临时文件再替换。
好感余额本身仍只在数据库 ``BotUser.affinity``，这里不存任何好感数值。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from .affinity_files import affinity_root
from .platform.identity import ChatIdentity, IdentityKind, Platform

T = TypeVar("T")

_LOCK = threading.RLock()
# 升级记录、礼物记录最多留多少条
HISTORY_LIMIT = 30
GIFT_LOG_LIMIT = 50


def users_dir(platform: Platform = Platform.QQ) -> Path:
    return affinity_root() / "users" / platform.value


# 旧 QQ 调用用内部 ID（即 QQ 号）。非 QQ 的内部 ID 仅供 SQL 使用，绝不当平台号。
_file_identity: ContextVar[tuple[int, ChatIdentity] | None] = ContextVar(
    "affinity_file_identity", default=None
)


@contextmanager
def user_files(user_id: int, identity: ChatIdentity) -> Iterator[None]:
    """只为当前任务的这个用户选取平台目录，不影响并发 QQ 请求。"""
    if identity.kind is not IdentityKind.USER or not (
        identity.platform_id.isascii() and identity.platform_id.isdecimal()
    ):
        msg = "好感文件需要十进制平台用户 ID"
        raise ValueError(msg)
    token = _file_identity.set((user_id, identity))
    try:
        yield
    finally:
        _file_identity.reset(token)


def account_files(user: Any) -> AbstractContextManager[None]:
    """数据库账号使用业务端同一目录，QQ 保留存量文件名（含旧负数 ID）。"""
    from .data_models.identity import QQ, user_identity

    return nullcontext() if user.platform == QQ else user_files(user.user_id, user_identity(user))


def _path(user_id: int) -> Path:
    bound = _file_identity.get()
    if bound is not None and bound[0] == user_id:
        identity = bound[1]
        return users_dir(identity.platform) / f"{identity.platform_id}.json"
    return users_dir() / f"{int(user_id)}.json"


def empty_record() -> dict[str, Any]:
    return {
        "version": 1,
        # 道具 {key: 数量}
        "inventory": {},
        # /叫我 设置的专属称呼
        "nickname": "",
        # 每日任务 {"day": "YYYY-MM-DD", "items": [...], "bonus_claimed": bool, "refreshed": int}
        "quests": {},
        # 今天送礼 {"day": ..., "count": n}
        "gifts_today": {},
        # 送过的礼物累计 {key: 次数}
        "gift_totals": {},
        # 最近送礼 [{key, count, at, group_id, affinity}]
        "gift_log": [],
        # 升级记录 [{level, at}]
        "levels": [],
        # 升级了还没在对话里提过的等级 {"level": ..., "at": ..., "private": bool, "group": bool}
        "pending_levelup": {},
        # 好感护盾到期日 YYYY-MM-DD
        "shield_until": "",
        # 签到暴击卡生效日（当天下一次签到积分翻倍）
        "lucky_day": "",
        # 衰减结算到哪天
        "decay_day": "",
        # 最近一次私聊来往的时间（久别问候用）与已问候的那一段
        "last_private": "",
        "care_for": "",
        # 互动 {"day": ..., "count": n, "by": {key: n}}
        "interact_today": {},
        "interact_totals": {},
        # 道具使用记录 [{key, at, note}]
        "item_log": [],
        # ── 3.0 羁绊（affinity_bond） ──
        # 认识第一天、每日涨幅、连续来往、心动瞬间计数、心情糖、回礼、纪念日、统计
        "bond": {},
        # 心动瞬间 [{kind: up/down, reason, at, channel, group_id, changed}]
        "moments": [],
        # Bot 来信 [{level, at, sent, text, sent_at}]
        "letters": [],
        # 周任务 {"week": "2026-W46", "items": [...], "bonus_claimed": bool}
        "weekly": {},
        # 今日缘分 {"day", "tier", "lucky_gift", "yi", "ji", "advice"}
        "fortune": {},
        # 已获得的徽章 {key: 日期}
        "badges": {},
    }


def _normalize(raw: Any) -> dict[str, Any]:
    record = empty_record()
    if not isinstance(raw, dict):
        return record
    for key, default in record.items():
        value = raw.get(key, default)
        if isinstance(default, list) and isinstance(value, list):
            record[key] = [item for item in value if isinstance(item, dict)]
        elif (isinstance(default, dict) and isinstance(value, dict)) or (isinstance(default, str) and isinstance(value, str)) or (isinstance(default, int) and isinstance(value, int)):
            record[key] = value
    if isinstance(raw.get("confirmed_actions"), dict):
        record["confirmed_actions"] = {str(k): v for k, v in raw["confirmed_actions"].items() if type(v) is int and v > 0}
    inventory = record["inventory"]
    record["inventory"] = {
        str(k): int(v) for k, v in inventory.items() if isinstance(v, int) and v > 0
    }
    return record


@dataclass(slots=True)
class StagedRecord:
    """Keep the existing store private to one action until its checks finish."""

    path: Path
    initial: bytes | None
    record: dict[str, Any]


_stage: ContextVar[StagedRecord | None] = ContextVar("affinity_stage", default=None)


def read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


class ProjectionPendingError(OSError):
    """A previously accepted SQL write has not been reconciled with this file."""


def require_available(path: Path) -> None:
    # Check outside load's fallback: a pending file must never look like an
    # empty inventory to a command, decay pass, or concurrent gift handler.
    if path.parent.name == "telegram" and read_bytes(path.with_suffix(".pending")) is not None:
        raise ProjectionPendingError


@contextmanager
def locked_user_path(user_id: int) -> Iterator[Path]:
    """Only for synchronous projection steps. Never hold this across an await."""
    with _LOCK:
        yield _path(user_id)


@contextmanager
def staged_record(user_id: int) -> Iterator[StagedRecord]:
    """Callers own the DB transaction. Discard unconfirmed updates by default."""
    path = _path(user_id)
    with _LOCK:
        require_available(path)
        initial = read_bytes(path)
        raw = json.loads(initial) if initial is not None else {}
        if not isinstance(raw, dict):
            raise OSError("好感资料无效。")
        current = StagedRecord(path, initial, _normalize(raw))
    token = _stage.set(current)
    try:
        yield current
    finally:
        _stage.reset(token)


def load(user_id: int) -> dict[str, Any]:
    path = _path(user_id)
    if (stage := _stage.get()) is not None and stage.path == path:
        return deepcopy(stage.record)
    with _LOCK:
        require_available(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return empty_record()
        except (OSError, ValueError):
            return empty_record()
    return _normalize(raw)


def save(user_id: int, record: dict[str, Any]) -> None:
    path = _path(user_id)
    if (stage := _stage.get()) is not None and stage.path == path:
        stage.record = deepcopy(record)
        return
    _write(path, record)


def _write(path: Path, record: dict[str, Any]) -> None:
    with _LOCK:
        require_available(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)


def update(user_id: int, fn: Callable[[dict[str, Any]], T]) -> T:
    with _LOCK:
        record = load(user_id)
        result = fn(record)
        save(user_id, record)
        return result


def exists(user_id: int) -> bool:
    with locked_user_path(user_id) as path:
        require_available(path)
        return path.exists()


def known_user_ids(platform: Platform = Platform.QQ) -> list[int]:
    try:
        names = [p.stem for p in users_dir(platform).glob("*.json")]
    except OSError:
        return []
    return sorted(int(name) for name in names if name.isdigit())


def delete(user_id: int) -> bool:
    path = _path(user_id)
    with _LOCK:
        require_available(path)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
    return True


def add_items(record: dict[str, Any], items: dict[str, int], *, cap: dict[str, int] | None = None) -> dict[str, int]:
    """往背包加道具（原地），返回实际加上的数量；``cap`` 是每种最多持有多少。"""

    inventory = record.setdefault("inventory", {})
    added: dict[str, int] = {}
    for key, count in items.items():
        if count <= 0:
            continue
        have = int(inventory.get(key, 0))
        limit = (cap or {}).get(key)
        target = have + int(count) if limit is None else min(have + int(count), limit)
        if target > have:
            inventory[key] = target
            added[key] = target - have
    return added


def take_item(record: dict[str, Any], key: str, count: int = 1) -> bool:
    inventory = record.setdefault("inventory", {})
    have = int(inventory.get(key, 0))
    if have < count:
        return False
    if have == count:
        inventory.pop(key, None)
    else:
        inventory[key] = have - count
    return True


def push_limited(record: dict[str, Any], key: str, entry: dict[str, Any], limit: int) -> None:
    rows = record.setdefault(key, [])
    rows.append(entry)
    if len(rows) > limit:
        del rows[: len(rows) - limit]


__all__ = [
    "GIFT_LOG_LIMIT",
    "HISTORY_LIMIT",
    "ProjectionPendingError",
    "StagedRecord",
    "account_files",
    "add_items",
    "delete",
    "empty_record",
    "exists",
    "known_user_ids",
    "load",
    "locked_user_path",
    "push_limited",
    "read_bytes",
    "require_available",
    "save",
    "staged_record",
    "take_item",
    "update",
    "user_files",
    "users_dir",
]
