"""Bind the shared group read tools to Telegram's actual current chat."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.exception import TelegramAdapterException
from sqlalchemy import case, select

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.memory.access import record_access
from src.plugins.yawn_core.yawn_agent.memory.retrieval import search_group_memories
from src.plugins.yawn_core.yawn_agent.memory.scope import live_group_summaries
from src.plugins.yawn_core.yawn_agent.tools.execution import NativeGroupReader

from .capture import _allowed_member, _mapped_user
from .context import telegram_group_history_items
from .member import current_group_member

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

    from nonebot.adapters.telegram import Bot
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
    from src.plugins.yawn_core.yawn_agent.memory.scope import TelegramMemoryReceiver


def telegram_group_history_reader(  # noqa: PLR0913 - verified identity and grants
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    group_id: int,
    bot_id: int,
    before_id: int,
    *,
    allowed: Callable[[], Awaitable[bool]],
    context_allowed: Callable[[], bool],
) -> Callable[[int], Awaitable[list[dict[str, Any]]]] | None:
    if not context_allowed():
        return None

    async def require_history() -> None:
        if not context_allowed() or not await allowed():
            msg = "当前 Telegram 群的历史查询已关闭"
            raise PermissionError(msg)

    async def read(limit: int) -> list[dict[str, Any]]:
        await require_history()
        async with session_factory() as session:
            items = await telegram_group_history_items(
                session, group_id, bot_id, before_id, limit
            )
        await require_history()
        return items

    return read


def telegram_group_memory_reader(  # noqa: PLR0913 - bound room and actor
    bot: Bot,
    requester: int,
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    receiver: TelegramMemoryReceiver,
    *,
    allowed: Callable[[], Awaitable[bool]],
    memory_on: Callable[[], bool],
) -> Callable[[str, int], Awaitable[list[AgentMemory]]] | None:
    if not memory_on():
        return None

    async def require_memory() -> None:
        if not await allowed() or not memory_on():
            msg = "当前 Telegram 群的记忆查询已关闭"
            raise PermissionError(msg)

    async def search(query: str, limit: int) -> list[AgentMemory]:
        await require_memory()
        async with session_factory() as session:
            rows = await search_group_memories(
                session,
                receiver.group_id,
                query,
                limit=limit,
                now=now_beijing(),
                receiver=receiver,
            )
            rows = await live_group_summaries(session, bot, receiver, requester, rows)
        await require_memory()
        record_access((int(row.id) for row in rows), now=now_beijing())
        return rows

    return search


async def _group_admins(
    bot: Bot,
    chat_id: int,
    group_key: int,
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    require_allowed: Callable[[], Awaitable[None]],
) -> list[dict[str, Any]]:
    await require_allowed()
    try:
        admins = await bot.get_chat_administrators(chat_id=chat_id)
    except TelegramAdapterException as exc:
        msg = "暂时无法读取 Telegram 群管理员"
        raise ValueError(msg) from exc
    await require_allowed()
    rows: list[dict[str, Any]] = []
    async with session_factory() as session:
        for admin in admins:
            if getattr(admin, "is_anonymous", False) or admin.user.is_bot:
                continue
            member_key = await _mapped_user(session, str(admin.user.id))
            if member_key is None or not await _allowed_member(
                session, group_key, member_key
            ):
                continue
            rows.append(
                {
                    "user_id": admin.user.id,
                    "nickname": admin.user.first_name,
                    "role": "owner" if admin.status == "creator" else "admin",
                    "title": getattr(admin, "custom_title", None),
                }
            )
    await require_allowed()
    return rows


async def _consenting_group_member_key(
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    group_key: int,
    native_id: int,
) -> int | None:
    async with session_factory() as session:
        key = await _mapped_user(session, str(native_id))
        if key is not None and await _allowed_member(session, group_key, key):
            return key
    return None



_SEARCH_COMMAND = re.compile(r"查找(?:本群)?成员[：:]\s*(.{1,40})")
_CANDIDATE_LIMIT = 5


def explicit_member_search(text: str) -> str | None:
    if not text.isprintable() or not (match := _SEARCH_COMMAND.fullmatch(text)):
        return None
    return match[1].strip().lstrip("@") or None


async def _scoped_member_candidates(
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    group_key: int,
    query: str,
) -> list[int]:
    matches = UserGroup.group_nickname.icontains(query, autoescape=True)
    async with session_factory() as session:
        rows = await session.scalars(
            select(BotUser.platform_id)
            .join(UserGroup, UserGroup.user_id == BotUser.user_id)
            .where(
                UserGroup.group_id == group_key,
                UserGroup.is_active,
                BotUser.platform == "telegram",
                (BotUser.platform_id == query) | matches,
            )
            .order_by(case((BotUser.platform_id == query, 0), else_=1), BotUser.user_id)
            .limit(_CANDIDATE_LIMIT)
        )
        return [int(value) for value in rows if value.isascii() and value.isdecimal()]


def telegram_group_reader(  # noqa: C901, PLR0913 - bound room and tool ports
    bot: Bot,
    chat_id: int,
    group_key: int,
    allowed: Callable[[], Awaitable[bool]],
    *,
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    admin_list_requested: bool = False,
    member_query: str | None = None,
    recent_messages: Callable[[int], Awaitable[list[dict[str, Any]]]] | None = None,
    search_memory: Callable[[str, int], Awaitable[list[AgentMemory]]] | None = None,
) -> NativeGroupReader:
    async def require_allowed() -> None:
        if not await allowed():
            msg = "当前 Telegram 群的资料查询已关闭"
            raise PermissionError(msg)

    async def group_info() -> dict[str, Any]:
        await require_allowed()
        try:
            chat = await bot.get_chat(chat_id=chat_id)
            if chat.id != chat_id or chat.type not in {"group", "supergroup"}:
                raise ValueError("未收到当前群资料")
            await require_allowed()
            count = await bot.get_chat_member_count(chat_id=chat_id)
        except TelegramAdapterException as exc:
            msg = "暂时无法读取 Telegram 群资料"
            raise ValueError(msg) from exc
        await require_allowed()
        return {"group_id": chat_id, "group_name": chat.title, "member_count": count}

    async def group_member(native_id: int) -> dict[str, Any]:
        await require_allowed()
        member_key = await _consenting_group_member_key(
            session_factory, group_key, native_id
        )
        if member_key is None:
            raise PermissionError("只能查询当前群内已登记且授权的成员")
        await require_allowed()
        try:
            member = await current_group_member(bot, chat_id, native_id)
        except (TelegramAdapterException, TimeoutError) as exc:
            msg = "暂时无法读取 Telegram 群成员资料"
            raise ValueError(msg) from exc
        if member is None:
            raise PermissionError("该成员不在当前群")
        if getattr(member, "is_anonymous", False) or member.user.is_bot:
            raise PermissionError("不能查询匿名管理员或机器人成员")
        await require_allowed()
        if member_key != await _consenting_group_member_key(
            session_factory, group_key, native_id
        ):
            raise PermissionError("该成员已撤销授权，或成员绑定已变化")
        role = {"creator": "owner", "administrator": "admin"}.get(
            member.status, "member"
        )
        return {
            "user_id": native_id,
            "nickname": member.user.first_name,
            "role": role,
            "title": getattr(member, "custom_title", None),
        }

    async def group_admins() -> list[dict[str, Any]]:
        return await _group_admins(
            bot, chat_id, group_key, session_factory, require_allowed
        )

    async def group_member_search(query: str) -> list[dict[str, Any]]:
        if member_query is None or query != member_query:
            raise PermissionError("只能搜索发言人本轮明确指定的成员名称")
        await require_allowed()
        candidates = await _scoped_member_candidates(
            session_factory, group_key, member_query
        )
        rows = []
        for native_id in candidates:
            try:
                row = await group_member(native_id)
            except (PermissionError, ValueError):
                continue
            rows.append(row)
        await require_allowed()
        return rows

    return NativeGroupReader(
        allowed,
        group_info,
        group_member,
        group_admins=group_admins if admin_list_requested else None,
        group_member_search=group_member_search if member_query is not None else None,
        recent_messages=recent_messages,
        search_memory=search_memory,
    )
