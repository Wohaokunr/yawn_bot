# ruff: noqa: TID252
"""Bind the original private group digest tool to one approved Telegram group."""

from __future__ import annotations

import os
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.memory.scope import (
    TelegramMemoryReceiver,
    live_group_summaries,
)
from src.plugins.yawn_core.yawn_agent.private.tools import (
    TOOLS_BY_NAME,
    ScopedPrivateLeaf,
    recent_summary_projection,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_PERMISSION, ToolError
from src.yawn_telegram_adapter import Adapter

from ..group.capture import _mapped_user

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

    from nonebot.adapters.telegram import Bot
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.yawn_agent.group.agent_bridge import RelayScope
    from src.plugins.yawn_core.yawn_agent.private.tools import PrivateToolContext

GROUP_RECENT_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT_GROUP_RECENT"
_TARGET = "绑定群"
_RECENT_REQUEST = re.compile(
    r"(?:请)?(?:帮我)?(?:看看?|查(?:看|一下)?|总结)?"
    r"(?:本 Bot (?:的)?)?绑定(?:的)?群(?:聊)?(?:里)?最近"
    r"(?:[聊说]了什么|(?:的)?(?:聊天|群聊)?摘要)"
    r"[？?。]?"
)
_CANDIDATE_LIMIT = 6


def explicit_group_recent(text: str) -> bool:
    return _RECENT_REQUEST.fullmatch(text.strip()) is not None


async def group_recent_leaf(  # noqa: C901 - same scope at data and delivery boundaries
    bot: Bot,
    scope: RelayScope,
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    allowed: Callable[[], Awaitable[bool]],
) -> tuple[ScopedPrivateLeaf, Callable[[], Awaitable[bool]]] | None:
    """No transcript export: only isolated, live-member scoped QQ digests."""
    from ..memory_link_tools import permits_group_digest

    adapter = bot.adapter
    if not isinstance(adapter, Adapter) or scope.bot_id != bot.self_id:
        return None
    chat_id, native_bot = int(scope.group.platform_id), int(bot.self_id)

    def configured() -> bool:
        return (
            os.getenv(GROUP_RECENT_FLAG) == "1"
            and adapter.allows_group_context(bot, chat_id)
            and permits_group_digest(scope)
        )

    if not configured() or not await allowed():
        return None
    try:
        async with session_factory() as session:
            bot_key = await _mapped_user(session, bot.self_id)
    except SQLAlchemyError:
        return None
    if bot_key is None or bot_key >= 0:
        return None
    receiver = TelegramMemoryReceiver(scope.group_id, bot_key, native_bot, chat_id)
    disclosed: dict[int, str] = {}

    async def current() -> bool:
        return configured() and await allowed() and configured()

    async def run(args: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:
        if (
            args != {"group": _TARGET}
            or ctx.user_id != scope.user_id
            or ctx.bot_id != native_bot
            or not await current()
        ):
            raise ToolError("只能查本人已授权的绑定群摘要。", code=ERROR_PERMISSION)
        now = now_beijing()
        async with session_factory() as session:
            rows = list(
                (
                    await session.scalars(
                        select(AgentMemory)
                        .where(
                            *receiver.summary_clauses,
                            AgentMemory.expires_at >= now,
                            AgentMemory.memory_key.startswith(
                                "tg_daily:", autoescape=True
                            ),
                        )
                        .order_by(AgentMemory.updated_at.desc(), AgentMemory.id.desc())
                        .limit(_CANDIDATE_LIMIT)
                    )
                ).all()
            )
            visible = await live_group_summaries(
                session, bot, receiver, scope.user_id, rows
            )
        if not await current():
            raise ToolError("绑定群摘要权限已失效。", code=ERROR_PERMISSION)
        summaries = recent_summary_projection(visible, now)
        disclosed.update({row.id: row.content for row, _ in summaries})
        return {
            "group": _TARGET,
            "summaries": [item for _, item in summaries],
            "empty": not summaries,
        }

    async def may_deliver() -> bool:
        if not disclosed:
            return True  # No protected digest was returned to the model.
        if not await current():
            return False
        try:
            async with session_factory() as session:
                rows = list(
                    (
                        await session.scalars(
                            select(AgentMemory).where(
                                *receiver.summary_clauses,
                                AgentMemory.id.in_(disclosed),
                                AgentMemory.expires_at >= now_beijing(),
                            )
                        )
                    ).all()
                )
                visible = await live_group_summaries(
                    session, bot, receiver, scope.user_id, rows
                )
        except (PermissionError, SQLAlchemyError):
            return False
        return {row.id: row.content for row in visible} == disclosed and await current()

    tool = replace(
        TOOLS_BY_NAME["group_recent"],
        description="只查本人已获准的绑定群摘要；不返回原文或成员资料。",
        properties={"group": {"type": "string", "enum": [_TARGET]}},
    )
    return ScopedPrivateLeaf(tool, run), may_deliver
