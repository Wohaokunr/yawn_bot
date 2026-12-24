# ruff: noqa: TID252
"""List a bounded subset of current, consenting Telegram group members."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.exception import TelegramAdapterException
from sqlalchemy import select

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.yawn_agent.memory.hygiene import (
    contains_pii,
    looks_like_instruction,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_PERMISSION, ToolError
from src.plugins.yawn_core.yawn_agent.tools.execution import (
    NativeToolBinding,
    ToolHandlerResult,
)
from src.plugins.yawn_core.yawn_agent.tools.handlers.member import project_member_list

from ..private.attachment_export import _original
from .member import current_group_member
from .reader import telegram_group_reader

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext

_MAX_ROSTER = 8
_REQUESTS = frozenset(
    {
        "列出本群成员",
        "列出群成员",
        "查看本群成员列表",
        "查本群成员列表",
        "本群成员列表",
    }
)


async def member_list_bindings(  # noqa: PLR0913 - exact scoped group tool
    *,
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    group_id: int,
    user_id: int,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    request_text: str,
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> dict[str, NativeToolBinding]:
    text = request_text.strip()
    if (
        text.strip(" 。？?!！") not in _REQUESTS
        or not _original(event)
        or incoming.scope != "group"
        or incoming.forwarded
        or getattr(event, "edit_date", None) is not None
        or not incoming.text.rstrip().endswith(text)
        or incoming.message_id != str(event.message_id)
        or incoming.chat.platform_id != str(event.chat.id)
        or incoming.sender.platform_id != str(event.from_.id)
        or not all(key < 0 for key in (group_id, user_id, bot_id))
    ):
        return {}
    binding = await scoped_member_list_binding(
        bot=bot, room=event.chat.id, actor=event.from_.id, group_id=group_id,
        user_id=user_id, allowed=allowed, session_factory=session_factory,
    )
    return {"list_group_members": binding} if binding is not None else {}


async def scoped_member_list_binding(  # noqa: PLR0913, C901 - explicit actor and native room
    *,
    bot: Bot,
    room: int,
    actor: int,
    group_id: int,
    user_id: int,
    allowed: Callable[[], Awaitable[bool]],
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> NativeToolBinding | None:
    """Share the identical consent-scoped roster for foreground and timed calls."""

    async def granted() -> bool:
        return os.getenv("TELEGRAM_GROUP_AGENT_READ_TOOLS") == "1" and await allowed()

    async def admin() -> bool:
        if not await granted():
            return False
        try:
            member = await current_group_member(bot, room, actor)
        except (TelegramAdapterException, TimeoutError):
            return False
        return (
            member is not None
            and member.status in {"creator", "administrator"}
            and not member.user.is_bot
            and not getattr(member, "is_anonymous", False)
            and await granted()
        )

    if not await admin():
        return None
    reader = telegram_group_reader(
        bot, room, group_id, granted, session_factory=session_factory
    )

    async def execute(
        args: dict[str, Any],
        context: ToolExecutionContext,
    ) -> ToolHandlerResult:
        if (context.group_id, context.actor_user_id) != (
            group_id,
            user_id,
        ) or not await admin():
            raise ToolError("仅限本群管理员查询。", code=ERROR_PERMISSION)
        async with session_factory() as session:
            pool = list(
                (
                    await session.scalars(
                        select(BotUser.platform_id)
                        .join(UserGroup)
                        .where(
                            UserGroup.group_id == group_id,
                            UserGroup.is_active.is_(True),
                            BotUser.platform == "telegram",
                            BotUser.user_id < 0,
                        )
                        .order_by(UserGroup.last_seen_at.desc(), BotUser.user_id)
                        .limit(_MAX_ROSTER)
                    )
                ).all()
            )
        rows = []
        for value in pool:
            if not value.isascii() or not value.isdecimal():
                continue
            try:
                row = await reader.group_member(int(value))
            except (PermissionError, ValueError):
                continue
            name = " ".join(str(row.get("nickname") or "").split())[:64]
            if not name or contains_pii(name) or looks_like_instruction(name):
                continue
            rows.append({**row, "nickname": name})
        if not await admin():
            raise ToolError("本群查询权限已失效。", code=ERROR_PERMISSION)
        return ToolHandlerResult(project_member_list(rows, args, partial=True))

    return NativeToolBinding(
        available=granted,
        execute=execute,
        fields=frozenset({"limit", "role"}),
        property_overrides={
            "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_ROSTER},
        },
    )
