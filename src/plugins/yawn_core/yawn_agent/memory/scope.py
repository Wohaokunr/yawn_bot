# ruff: noqa: TID252
"""可见范围随会话确定。QQ 使用群分区，Telegram 另按实际接收消息的 Bot 分区。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.exception import TelegramAdapterException
from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from src.plugins.yawn_core.data_models.agent_memory import AgentMemory, AgentPrivacy
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
from src.plugins.yawn_core.data_models.user_feature import UserFeature
from src.plugins.yawn_core.data_models.user_group import UserGroup

from ..adapters.telegram.group.member import current_group_member

if TYPE_CHECKING:
    from datetime import datetime

    from nonebot.adapters.telegram import Bot
    from nonebot_plugin_orm import async_scoped_session
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

SCOPED_GROUP_VISIBILITY = "telegram_group"
_CURSOR_KIND = "compaction_cursor"
_CURSOR_KEY = "last_compacted_message"
MEMORY_CONTRIBUTOR_LIMIT = 7
MEMORY_MEMBER_CHECK_LIMIT = MEMORY_CONTRIBUTOR_LIMIT + 1


def qq_memory_clauses() -> tuple[ColumnElement[bool], ...]:
    return (
        AgentMemory.scope == "group",
        AgentMemory.visibility.in_(("group", "public")),
    )


@dataclass(frozen=True, slots=True)
class TelegramMemoryReceiver:
    group_id: int
    bot_id: int  # canonical Telegram BotUser key, as stored on GroupAgentMessage
    native_bot_id: int  # exact verified receiver (up to 16 decimal digits)
    native_chat_id: int

    @property
    def memory_scope(self) -> str:
        return f"gg{self.native_bot_id:014x}"

    @property
    def summary_clauses(self) -> tuple[ColumnElement[bool], ...]:
        return (
            AgentMemory.group_id == self.group_id,
            AgentMemory.scope == self.memory_scope,
            AgentMemory.visibility == SCOPED_GROUP_VISIBILITY,
            AgentMemory.memory_type == "summary",
            AgentMemory.source_kind == "auto",
            AgentMemory.subject_user_id == 0,
        )


def summary_visible_to_group(row: AgentMemory, allowed_members: set[int]) -> bool:
    # Scoped summaries always record all contributors, not just the retained evidence.
    people = set(row.related_user_ids or ())
    return bool(people) and people <= allowed_members


async def group_memory_members(
    session: AsyncSession | async_scoped_session,
    group_id: int,
    *,
    users: set[int] | None = None,
) -> set[int]:
    """Current Telegram membership, feature and privacy permission."""
    return set(
        (
            await session.scalars(
                select(UserGroup.user_id)
                .join(BotUser, BotUser.user_id == UserGroup.user_id)
                .where(
                    UserGroup.group_id == group_id,
                    *((UserGroup.user_id.in_(users),) if users is not None else ()),
                    UserGroup.is_active.is_(True),
                    BotUser.platform == "telegram",
                    ~select(AgentPrivacy.user_id)
                    .where(
                        AgentPrivacy.group_id == group_id,
                        AgentPrivacy.user_id == UserGroup.user_id,
                        AgentPrivacy.opted_out.is_(True),
                    )
                    .exists(),
                    ~select(UserFeature.user_id)
                    .where(
                        UserFeature.group_id == group_id,
                        UserFeature.user_id == UserGroup.user_id,
                        UserFeature.feature == "group_agent",
                        UserFeature.enabled.is_(False),
                    )
                    .exists(),
                )
            )
        ).all()
    )


async def confirm_memory_members(
    session: AsyncSession | async_scoped_session,
    bot: Bot,
    receiver: TelegramMemoryReceiver,
    users: set[int],
) -> set[int]:
    """Batch only bounded, canonical member identities; errors never imply presence."""
    if not users:
        return set()
    if (
        len(users) > MEMORY_MEMBER_CHECK_LIMIT
        or str(receiver.native_bot_id) != bot.self_id
    ):
        msg = "无法确认本群记忆的所有相关成员"
        raise PermissionError(msg)
    keys = [
        (
            key,
            int(native),
        )
        for key, native in (
            await session.execute(
                select(BotUser.user_id, BotUser.platform_id).where(
                    BotUser.platform == "telegram", BotUser.user_id.in_(users)
                )
            )
        )
        .tuples()
        .all()
        if native.isascii() and native.isdecimal() and int(native) > 0
    ]

    async def verify(key: int, native: int) -> int | None:
        return (
            key
            if await current_group_member(bot, receiver.native_chat_id, native)
            else None
        )

    try:
        verified = await asyncio.gather(*(verify(key, native) for key, native in keys))
    except (TelegramAdapterException, TimeoutError) as exc:
        msg = "暂时无法确认本群记忆的相关成员"
        raise PermissionError(msg) from exc
    # Recheck DB consent after the native lookups, not only before them.
    return {key for key in verified if key is not None} & await group_memory_members(
        session, receiver.group_id, users=users
    )


async def live_group_summaries(
    session: AsyncSession | async_scoped_session,
    bot: Bot,
    receiver: TelegramMemoryReceiver,
    requester: int,
    rows: list[AgentMemory],
) -> list[AgentMemory]:
    """Check the requester and every contributor of each returned summary."""
    needed = {requester}
    candidates: list[AgentMemory] = []
    for row in rows:
        contributors = set(row.related_user_ids or ())
        if contributors and len(needed | contributors) <= MEMORY_MEMBER_CHECK_LIMIT:
            candidates.append(row)
            needed.update(contributors)
    confirmed = await confirm_memory_members(session, bot, receiver, needed)
    if requester not in confirmed:
        msg = "只对当前群内授权的成员开放群记忆"
        raise PermissionError(msg)
    return [row for row in candidates if summary_visible_to_group(row, confirmed)]


@dataclass(frozen=True, slots=True)
class ReceiverCursor:
    row_id: int = 0
    received_at: datetime | None = None

    def pending(self) -> ColumnElement[bool]:
        if self.received_at is None:
            return GroupAgentMessage.id > self.row_id
        # Row IDs may be reused when SQLite purges the latest raw rows.
        return or_(
            GroupAgentMessage.received_at > self.received_at,
            and_(
                GroupAgentMessage.received_at == self.received_at,
                GroupAgentMessage.id > self.row_id,
            ),
        )


async def receiver_cursor(
    session: AsyncSession, receiver: TelegramMemoryReceiver
) -> ReceiverCursor:
    result = (
        await session.execute(
            select(AgentMemory.content, AgentMemory.updated_at).where(
                AgentMemory.group_id == receiver.group_id,
                AgentMemory.scope == receiver.memory_scope,
                AgentMemory.memory_type == _CURSOR_KIND,
                AgentMemory.memory_key == _CURSOR_KEY,
                AgentMemory.subject_user_id == 0,
                AgentMemory.visibility == "internal",
            )
        )
    ).one_or_none()
    return (
        ReceiverCursor(int(result.content), result.updated_at)
        if result
        else ReceiverCursor()
    )


async def advance_receiver_cursor(
    session: AsyncSession, receiver: TelegramMemoryReceiver, cursor: ReceiverCursor
) -> None:
    # Same DB transaction as the summary. Rebuild/privacy wipes these auto rows.
    stmt = sqlite_insert(AgentMemory).values(
        scope=receiver.memory_scope,
        group_id=receiver.group_id,
        subject_user_id=0,
        memory_type=_CURSOR_KIND,
        memory_key=_CURSOR_KEY,
        content=str(cursor.row_id),
        source_kind="auto",
        visibility="internal",
        updated_at=cursor.received_at,
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                "scope",
                "group_id",
                "subject_user_id",
                "memory_type",
                "memory_key",
            ],
            set_={
                "content": stmt.excluded.content,
                "updated_at": stmt.excluded.updated_at,
            },
        )
    )
