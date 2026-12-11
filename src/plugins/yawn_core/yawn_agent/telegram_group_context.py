"""Load only the authorized Telegram room's text through the group context core."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from src.plugins.yawn_core.data_models.bot_user import BotUser

from .context import now_beijing
from .context_budget import pack_context
from .context_history import history_message_payload, select_context_messages
from .context_repository import AgentContextRepository
from .schedule_wake import WAKE_TRIGGER_SOURCE, current_wake

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage

    from .context import CurrentTurn

_TEXT_FIELDS = {"message_id", "user_id", "text", "name", "role", "minutes_ago"}


async def telegram_group_text_rows(
    session: AsyncSession, group_id: int, bot_id: int, before_id: int | None,
    *, now: datetime,
) -> list[GroupAgentMessage]:
    """Use the same room, Bot, retention and member consent for both readers."""
    repo = AgentContextRepository(session)
    scope = await repo.load_scope_metadata(group_id)
    if scope.group is None or scope.group.platform != "telegram":
        return []
    rows = await repo.load_recent_messages(
        group_id,
        now,
        bot_id=bot_id,
        opted_out=scope.opted_out_user_ids,
        message_cutoff=now,
        exclude_message_id=None,
        telegram_before_id=before_id,
        telegram_history=True,
    )
    return [
        row
        for row in reversed(rows)
        if row.normalized_text.strip() and not row.media_refs and not row.forward_tree
    ]


async def telegram_group_history_items(
    session: AsyncSession, group_id: int, bot_id: int, before_id: int, limit: int
) -> list[dict[str, Any]]:
    """Return bounded text and native user IDs for the shared history tool."""
    rows = (
        await telegram_group_text_rows(
            session, group_id, bot_id, before_id, now=now_beijing()
        )
    )[-limit:]
    if not rows:
        return []
    native_ids = dict(
        (
            await session.execute(
                select(BotUser.user_id, BotUser.platform_id).where(
                    BotUser.platform == "telegram",
                    BotUser.user_id.in_({row.user_id for row in rows}),
                )
            )
        )
        .tuples()
        .all()
    )
    return [
        {
            "message_id": row.message_id,
            "user_id": int(native),
            "name": (row.sender_name or native)[:64],
            "text": row.normalized_text[:800],
        }
        for row in rows
        if (native := native_ids.get(row.user_id))
        and native.isascii()
        and native.isdecimal()
    ]


async def telegram_group_text_context(
    session: AsyncSession,
    group_id: int,
    bot_id: int,
    current: CurrentTurn,
    *,
    model: str,
) -> dict[str, Any]:
    context: dict[str, Any] = {"group": {"name": "Telegram"}}
    if current.message_id is None:
        wake = current_wake()
        # A leased wake has no inbound Telegram update or native message ID.
        if (
            current.trigger != WAKE_TRIGGER_SOURCE
            or wake is None or wake.group_id != group_id
            or wake.creator_user_id != current.user_id
        ):
            return context
    now = now_beijing()
    rows = await telegram_group_text_rows(
        session, group_id, bot_id, current.message_id, now=now
    )
    history = [
        {
            key: value
            for key, value in history_message_payload(
                row, context_now=now, previous_at=None
            ).items()
            if key in _TEXT_FIELDS
        }
        for row in rows
    ]
    selected = select_context_messages(
        history, focus_user_ids=[current.user_id], query_text=current.content
    )
    packed = pack_context(
        messages=selected.messages,
        members=[],
        memories=[],
        relations=[],
        model=model,
        completion_reserve=800,
        target_context_limit=2400,
    )
    context["messages"] = packed.messages
    return context
