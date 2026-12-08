"""Load only the authorized Telegram room's text through the group context core."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .context import now_beijing
from .context_budget import pack_context
from .context_history import history_message_payload, select_context_messages
from .context_repository import AgentContextRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from .context import CurrentTurn

_TEXT_FIELDS = {"message_id", "user_id", "text", "name", "role", "minutes_ago"}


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
        return context
    repo = AgentContextRepository(session)
    scope = await repo.load_scope_metadata(group_id)
    if scope.group is None or scope.group.platform != "telegram":
        return context
    now = now_beijing()
    rows = await repo.load_recent_messages(
        group_id,
        now,
        bot_id=bot_id,
        opted_out=scope.opted_out_user_ids,
        message_cutoff=now,
        exclude_message_id=None,
        telegram_before_id=current.message_id,
    )
    history = [
        {
            key: value
            for key, value in history_message_payload(
                row, context_now=now, previous_at=None
            ).items()
            if key in _TEXT_FIELDS
        }
        for row in reversed(rows)
        if row.normalized_text.strip() and not row.media_refs and not row.forward_tree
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
