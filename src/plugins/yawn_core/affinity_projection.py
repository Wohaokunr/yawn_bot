"""Recover a Telegram inventory from its authoritative points transaction.

SQLite serializes the decision. The adjacent fence contains no inventory; it
prevents legacy file readers/writers from using stale data during a commit or
recovery. A fresh BEGIN IMMEDIATE distinguishes rollback from an acknowledged
or unacknowledged commit. Neither case re-runs any game service.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text, update

from . import affinity_store as store
from .data_models.bot_user import BotUser

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _sync_directory(parent: Path) -> None:
    if os.name == "posix":
        fd = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _serialize(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class Fence:
    owner: int
    native: str
    bot: int
    source: int
    transaction: str
    before: str | None
    after: str

    def encoded(self) -> bytes:
        return _serialize(asdict(self)).encode()

    def verify(self, path: Path) -> None:
        if store.read_bytes(path.with_suffix(".pending")) != self.encoded():
            raise store.ProjectionPendingError

    def release(self, *, applied: bool) -> None:
        with store.locked_user_path(self.owner) as path:
            self.verify(path)
            if _digest(store.read_bytes(path)) != (
                self.after if applied else self.before
            ):
                raise store.ProjectionPendingError
            path.with_suffix(".pending").unlink()
            _sync_directory(path.parent)


def _held(path: Path, fence: Fence) -> Path:
    return path.with_suffix(f".{hashlib.sha256(fence.encoded()).hexdigest()}.held")


def _finish_rename(path: Path, fence: Fence) -> None:
    """Handle a previous interruption after moving the old file aside."""
    old = _held(path, fence)
    previous = store.read_bytes(old)
    if previous is None:
        return
    if store.read_bytes(path) is None:
        # Never replace a concurrent writer. Even a file changed just before
        # the rename is put back intact if its original name is still free.
        os.link(old, path)
    if _digest(previous) != fence.before or _digest(store.read_bytes(path)) not in (
        fence.before,
        fence.after,
    ):
        raise store.ProjectionPendingError
    old.unlink()
    _sync_directory(path.parent)


@contextmanager
def _durable_temp(path: Path, record: bytes) -> Iterator[Path]:
    out = NamedTemporaryFile(dir=path.parent, delete=False)  # noqa: SIM115
    tmp = path.parent / out.name
    try:
        with out:
            out.write(record)
            out.flush()
            os.fsync(out.fileno())
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def _write_projection(path: Path, record: bytes, fence: Fence) -> None:
    with _durable_temp(path, record) as tmp:
        # Recheck immediately before rename, not just at the time of preview.
        fence.verify(path)
        if _digest(store.read_bytes(path)) != fence.before:
            raise store.ProjectionPendingError
        # A prior digest check alone does not make replace() a CAS operation.
        # Install exclusively. A concurrent writer wins, retaining SQL pending.
        try:
            if fence.before is not None:
                old = _held(path, fence)
                path.rename(old)
                _sync_directory(path.parent)
                if _digest(store.read_bytes(old)) != fence.before:
                    raise store.ProjectionPendingError
            os.link(tmp, path)
            _sync_directory(path.parent)
        finally:
            _finish_rename(path, fence)


@dataclass(frozen=True, slots=True)
class Owner:
    uid: int
    native: str
    bot: int

    def _where(self) -> tuple[Any, ...]:
        return (
            BotUser.user_id == self.uid,
            BotUser.platform == "telegram",
            BotUser.platform_id == self.native,
        )

    def prepare(self, stage: store.StagedRecord, source: int) -> tuple[Fence, str]:
        """Flush a small exclusive barrier before committing any SQL effects."""
        if stage.record.get("confirmed_actions", {}).get(str(self.bot)) != source:
            raise store.ProjectionPendingError
        record = _serialize(stage.record)
        fence = Fence(
            self.uid,
            self.native,
            self.bot,
            source,
            uuid.uuid4().hex,
            _digest(stage.initial),
            hashlib.sha256(record.encode()).hexdigest(),
        )
        with store.locked_user_path(self.uid) as path:
            if (
                path != stage.path
                or path.parent.name != "telegram"
                or path.stem != self.native
                or store.read_bytes(path) != stage.initial
            ):
                raise store.ProjectionPendingError
            path.parent.mkdir(parents=True, exist_ok=True)
            # Require exclusive installation support *before* committing SQL.
            with _durable_temp(path, fence.encoded()) as tmp:
                os.link(tmp, path.with_suffix(".pending"))
                _sync_directory(path.parent)
        return fence, _serialize({"fence": asdict(fence), "record": record})

    async def replace(
        self,
        db: AsyncSession,
        old: str | None,
        new: str | None,
    ) -> None:
        stmt = (
            update(BotUser)
            .where(*self._where(), BotUser.pending_affinity == old)
            .values(pending_affinity=new)
            .returning(BotUser.user_id)
            .execution_options(synchronize_session=False)
        )
        if (await db.scalar(stmt)) != self.uid:
            raise store.ProjectionPendingError

    def _materialize(  # noqa: C901 - only exact before/after hashes are admissible
        self, packed: str | None
    ) -> tuple[Fence, bool] | None:
        with store.locked_user_path(self.uid) as path:
            encoded = store.read_bytes(path.with_suffix(".pending"))
            if encoded is None and packed is None:
                return None
            if (
                encoded is None
                or path.stem != self.native
                or path.parent.name != "telegram"
            ):
                raise store.ProjectionPendingError
            try:
                fence = Fence(**json.loads(encoded))
            except (TypeError, ValueError) as exc:
                raise store.ProjectionPendingError from exc
            if (fence.owner, fence.native, fence.bot) != (
                self.uid,
                self.native,
                self.bot,
            ):
                raise store.ProjectionPendingError
            fence.verify(path)
            _finish_rename(path, fence)
            current = _digest(store.read_bytes(path))
            if current not in (fence.before, fence.after):
                raise store.ProjectionPendingError
            if packed is None:
                # Either the points transaction rolled back without publishing,
                # or our cleanup committed before the previous process exited.
                return fence, current == fence.after
            payload = json.loads(packed)
            if not isinstance(payload, dict) or payload.get("fence") != asdict(fence):
                raise store.ProjectionPendingError
            record = payload.get("record")
            if not isinstance(record, str) or _digest(record.encode()) != fence.after:
                raise store.ProjectionPendingError
            if current != fence.after:
                _write_projection(path, record.encode(), fence)
            if _digest(store.read_bytes(path)) != fence.after:
                raise store.ProjectionPendingError
            return fence, True

    async def recover(self, db: AsyncSession) -> tuple[Fence, bool] | None:
        """Use a fresh session, after closing the uncertain transaction."""
        await db.execute(text("BEGIN IMMEDIATE"))
        stmt = select(BotUser.pending_affinity).where(*self._where())
        packed = (await db.execute(stmt)).scalar_one()
        resolved = self._materialize(packed)
        if resolved is not None:
            fence, applied = resolved
            if packed is not None:
                await self.replace(db, packed, None)
                await db.commit()
            fence.release(applied=applied)
        return resolved
