"""Store QQ suppression rules in the receiver SQL transaction."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from src.plugins.yawn_core.data_models.agent_memory import AgentMemory

from . import memory_link
from .memory_hygiene import sanitize_fact

if TYPE_CHECKING:
    from .group_memory_scope import TelegramMemoryReceiver

_KEY = "self_fact_filters"
_VISIBILITY = "telegram_internal"
_SCOPE_LENGTH = 16


@dataclass(frozen=True, slots=True)
class PrivateReceiver:
    """The existing Telegram Agent facts partition; never a global QQ user."""

    memory_scope: str
    group_id: None = None


def private_receiver(scope: str) -> PrivateReceiver | None:
    if (
        len(scope) == _SCOPE_LENGTH
        and scope.startswith("ta")
        and all(char in "0123456789abcdef" for char in scope[2:])
    ):
        return PrivateReceiver(scope)
    return None


def _rows(receiver: TelegramMemoryReceiver | PrivateReceiver, users: set[int]) -> Any:
    return select(AgentMemory).where(
        AgentMemory.group_id == receiver.group_id,
        AgentMemory.scope == receiver.memory_scope,
        AgentMemory.memory_type == "forget_filter",
        AgentMemory.memory_key == _KEY,
        AgentMemory.visibility == _VISIBILITY,
        AgentMemory.subject_user_id.in_(users),
        AgentMemory.source_kind == "agent",
    )


def _record(row: AgentMemory | None) -> dict[str, Any]:
    if row is None:
        return {}
    items = json.loads(row.content)
    if not isinstance(items, list) or row.related_user_ids != [row.subject_user_id]:
        msg = "无效的本群记忆过滤记录"
        raise ValueError(msg)
    return {memory_link.KEY: {"tombstones": items}}


async def load_filters(
    db: Any,
    receiver: TelegramMemoryReceiver | PrivateReceiver,
    users: set[int],
    now: datetime,
) -> dict[int, memory_link.LinkState]:
    if not users or not memory_link.enabled():
        return {}
    rows = (await db.execute(_rows(receiver, users))).scalars()
    return {
        int(row.subject_user_id): memory_link.state_from_record(_record(row), now=now)
        for row in rows
    }


async def update_filter(  # noqa: PLR0913
    db: Any,
    receiver: TelegramMemoryReceiver | PrivateReceiver,
    user_id: int,
    *,
    now: datetime,
    key: str | None,
    keyword: str | None = None,
    remember: str | None = None,
) -> bool:
    """The per-user QQ store is not a Telegram store. Keep only its bounded rules."""
    if not memory_link.enabled():
        return False
    row = await db.scalar(_rows(receiver, {user_id}))
    record = _record(row)
    if remember is not None:
        if not key or not memory_link.clear_tombstones_for(
            user_id,
            key,
            remember,
            now=now,
            everywhere=False,
            group_id=receiver.group_id,
            record=record,
        ):
            return False
    else:
        # Invalid or private input must not be retained, even in an internal filter.
        if keyword and sanitize_fact(keyword) != keyword:
            keyword = None
        keys = (
            (key,)
            if key or (keyword and receiver.group_id is None)
            else memory_link.SHAREABLE_KEYS
        )
        if not key and receiver.group_id is not None:
            keys = (*keys, "recurring_topic")
        for category in keys:
            memory_link.add_tombstone(
                user_id,
                key=category,
                keyword=keyword,
                scope="group" if receiver.group_id is not None else "private",
                group_id=receiver.group_id,
                now=now,
                record=record,
            )
    entries = memory_link.state_from_record(record, now=now).tombstones
    if not entries:
        if row is not None:
            await db.delete(row)
        return False
    if row is None:
        row = AgentMemory(
            group_id=receiver.group_id,
            scope=receiver.memory_scope,
            subject_user_id=user_id,
            related_user_ids=[user_id],
            source_kind="agent",
            visibility=_VISIBILITY,
            memory_type="forget_filter",
            memory_key=_KEY,
        )
        db.add(row)
    row.content = json.dumps(entries, ensure_ascii=False)
    row.expires_at = now + timedelta(days=max(1, memory_link.tombstone_days()))
    return True
