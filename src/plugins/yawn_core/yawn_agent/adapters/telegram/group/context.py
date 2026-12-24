"""Load only the authorized Telegram room's text through the group context core."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
from src.plugins.yawn_core.data_models.bot_group import BotGroup
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.data_models.group_feature import GroupFeature
from src.plugins.yawn_core.yawn_agent.context.budget import pack_context
from src.plugins.yawn_core.yawn_agent.context.history import (
    history_message_payload,
    select_context_messages,
)
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.context.repository import AgentContextRepository
from src.plugins.yawn_core.yawn_agent.group.insights.position import group_positions
from src.plugins.yawn_core.yawn_agent.group.insights.prompt import relation_lines
from src.plugins.yawn_core.yawn_agent.memory.access import record_access
from src.plugins.yawn_core.yawn_agent.memory.bot_bond import load_context_bonds
from src.plugins.yawn_core.yawn_agent.memory.hygiene import reject_reason
from src.plugins.yawn_core.yawn_agent.memory.scope import (
    MEMORY_MEMBER_CHECK_LIMIT,
    TelegramMemoryReceiver,
    confirm_memory_members,
    summary_visible_to_group,
)
from src.plugins.yawn_core.yawn_agent.memory.self_service import _subject_rows
from src.plugins.yawn_core.yawn_agent.schedule.wake import (
    WAKE_TRIGGER_SOURCE,
    current_wake,
)
from src.yawn_telegram_adapter import Adapter

if TYPE_CHECKING:
    from datetime import datetime

    from nonebot.adapters.telegram import Bot
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
    from src.plugins.yawn_core.yawn_agent.context.models import CurrentTurn

_TEXT_FIELDS = {"message_id", "user_id", "text", "name", "role", "minutes_ago"}


async def telegram_group_text_rows(
    session: AsyncSession,
    group_id: int,
    bot_id: int,
    before_id: int | None,
    *,
    now: datetime,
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


async def _memory_grants(
    db: AsyncSession, bot: Bot, receiver: TelegramMemoryReceiver
) -> tuple[str, set[str]]:
    """入站和原生核验后各读一次授权。只支持当前 Bot 在这个群内已开放的读取能力。"""
    grants: set[str] = set()
    if os.getenv("TELEGRAM_GROUP_AGENT_READ_TOOLS") == "1":
        grants.add("summary")
    if os.getenv("TELEGRAM_GROUP_AGENT_PROFILE_TOOLS") == "1":
        grants.add("people")
    adapter = bot.adapter
    chat = receiver.native_chat_id
    if (
        not grants
        or not isinstance(adapter, Adapter)
        or not adapter.allows_group_context(bot, chat)
        or not adapter.allows_group_memory_compaction(bot, chat)
        or not adapter.allows_group_dialogue(bot, chat)
        or str(receiver.native_bot_id) != bot.self_id
    ):
        return "", set()
    row = (
        await db.execute(
            select(BotGroup.group_name)
            .join(GroupAgentConfig, GroupAgentConfig.group_id == BotGroup.group_id)
            .join(GroupFeature, GroupFeature.group_id == BotGroup.group_id)
            .where(
                GroupFeature.feature == "group_agent",
                GroupFeature.enabled.is_(True),
                BotGroup.group_id == receiver.group_id,
                BotGroup.platform == "telegram",
                BotGroup.platform_id == str(chat),
                GroupAgentConfig.enabled.is_(True),
                select(BotUser.user_id)
                .where(
                    BotUser.user_id == receiver.bot_id,
                    BotUser.platform == "telegram",
                    BotUser.platform_id == bot.self_id,
                )
                .exists(),
            )
        )
    ).one_or_none()
    if not row:
        return "", set()
    return row[0] or "Telegram", grants


async def _summaries(
    db: AsyncSession, receiver: TelegramMemoryReceiver, needed: set[int], now: datetime
) -> list[AgentMemory]:
    rows = await db.scalars(
        select(AgentMemory)
        .where(*receiver.summary_clauses, AgentMemory.expires_at >= now)
        .order_by(AgentMemory.updated_at.desc(), AgentMemory.id.desc())
        .limit(3)
    )
    result = []
    for row in rows:
        contributors = set(row.related_user_ids or [])
        if contributors and len(needed | contributors) <= MEMORY_MEMBER_CHECK_LIMIT:
            result.append(row)
            needed.update(contributors)
    return result


async def _relationships(  # noqa: PLR0913
    db: AsyncSession,
    receiver: TelegramMemoryReceiver,
    current: CurrentTurn,
    *,
    names: dict[int, str],
    confirmed: set[int],
    now: datetime,
) -> dict[str, Any]:
    group, speaker = receiver.group_id, current.user_id
    view: dict[str, Any] = {}
    edges = await AgentContextRepository(db).load_relations(
        group,
        opted_out=set(),
        participant_ids={speaker},
        receiver_bot_id=receiver.bot_id,
    )
    view["relations"] = relation_lines(
        [
            edge
            for edge in edges
            if {edge.subject_user_id, edge.object_user_id} <= confirmed & names.keys()
        ],
        names,
        now=now,
    )
    bonds = await load_context_bonds(
        db,
        group,
        bot_id=receiver.bot_id,
        speaker_id=speaker,
        participant_ids=[],
        opted_out=set(),
        name_by_id=names,
        recent_texts=[current.content],
        now=now,
        receiver=receiver,
    )
    if bonds.views:
        view["bot_bonds"] = bonds.views
        record_access(bonds.memory_ids, now=now)
    positions = await group_positions(
        db, {group}, now=now, bot_id=receiver.bot_id, allowed_members=confirmed
    )
    if place := positions.get((group, receiver.bot_id)):
        view["my_place"] = place.description
    return view


async def _social_context(  # noqa: PLR0913
    db: AsyncSession,
    bot: Bot,
    receiver: TelegramMemoryReceiver,
    current: CurrentTurn,
    history: list[dict[str, Any]],
    *,
    now: datetime,
) -> dict[str, Any]:
    name, grants = await _memory_grants(db, bot, receiver)
    if not grants:
        return {}
    group = receiver.group_id
    speaker = current.user_id
    needed = {speaker}
    summaries = (
        await _summaries(db, receiver, needed, now) if "summary" in grants else []
    )
    names = {speaker: current.name}
    for message in reversed(history):
        uid = int(message["user_id"])
        if message.get("role") != "bot" and (
            uid in needed or len(needed) < MEMORY_MEMBER_CHECK_LIMIT
        ):
            needed.add(uid)
            names.setdefault(uid, str(message.get("name") or "群友"))
    try:
        confirmed = await confirm_memory_members(db, bot, receiver, needed)
    except PermissionError:
        return {"messages": []}
    if speaker not in confirmed or (name, grants) != await _memory_grants(
        db, bot, receiver
    ):
        return {"messages": []}
    # 平台确认已离群时，本地成员表可能滞后，不能又从历史把内容带进来。
    view: dict[str, Any] = {
        "group_id": group,
        "group_name": name,
        "messages": [
            msg
            for msg in history
            if msg["user_id"] in confirmed
            or (msg.get("role") == "bot" and msg["user_id"] == receiver.bot_id)
        ],
    }
    facts = [row for row in summaries if summary_visible_to_group(row, confirmed)]
    if "people" in grants:
        own = await _subject_rows(db, group, speaker, receiver=receiver)
        facts.extend(
            sorted(
                (r for r in own.values() if not r.expires_at or r.expires_at >= now),
                key=lambda r: (r.memory_type != "core", r.memory_key),
            )
        )
    view["memories"] = [
        {
            "key": row.memory_key,
            "type": row.memory_type,
            "content": row.content[:300],
            **(
                {"source_scope": "group_summary"}
                if row.memory_type == "summary"
                else {
                    "subject_user_id": speaker,
                    "subject_name": current.name,
                    "source_scope": "speaker",
                    **({"self_told": True} if row.source_kind == "agent" else {}),
                }
            ),
            "_id": row.id,
        }
        for row in facts
        if not reject_reason(row.content)
    ]
    if "people" in grants:
        view.update(
            await _relationships(
                db, receiver, current, names=names, confirmed=confirmed, now=now
            )
        )
    return view


async def telegram_group_text_context(  # noqa: PLR0913
    session: AsyncSession,
    group_id: int,
    bot_id: int,
    current: CurrentTurn,
    *,
    model: str,
    bot: Bot | None = None,
    native_chat_id: int | None = None,
) -> dict[str, Any]:
    context: dict[str, Any] = {"group": {"name": "Telegram"}}
    if current.message_id is None:
        wake = current_wake()
        # A leased wake has no inbound Telegram update or native message ID.
        if (
            current.trigger != WAKE_TRIGGER_SOURCE
            or wake is None
            or wake.group_id != group_id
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
        history,
        focus_user_ids=[current.user_id],
        query_text=(
            None if current.trigger in {"active", "followup"} else current.content
        ),
    )
    if bot and native_chat_id and current.message_id is not None:
        receiver = TelegramMemoryReceiver(
            group_id, bot_id, int(bot.self_id), native_chat_id
        )
        social = await _social_context(
            session, bot, receiver, current, selected.messages, now=now
        )
        if social:
            context = social
    packed = pack_context(
        messages=context.get("messages", selected.messages),
        members=[],
        memories=context.get("memories", []),
        relations=context.get("relations", []),
        bot_bonds=context.get("bot_bonds", []),
        my_place=context.get("my_place", ""),
        model=model,
        completion_reserve=800,
        target_context_limit=2400,
    )
    if "memories" in context:
        record_access(packed.memory_ids, now=now)
        context["memories"] = packed.memories
        context["relations"] = packed.relations
    context["messages"] = packed.messages
    return context
