"""Project native grants into the original QQ group tool registry."""

from __future__ import annotations

import asyncio
import os
from functools import partial
from typing import TYPE_CHECKING, Any, TypedDict

from nonebot.adapters.telegram.exception import TelegramAdapterException

from .telegram_group_business_tools import business_bindings
from .telegram_group_file_catalog import file_query, is_catalog_request, named_document
from .telegram_group_member import current_group_member

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .tool_execution import NativeToolBinding


class _NativeTurn(TypedDict):
    bot: Bot
    event: GroupMessageEvent
    incoming: IncomingMessage
    group_id: int
    user_id: int
    bot_id: int
    allowed: Callable[[], Awaitable[bool]]


async def _web_admin(bot: Bot, event: GroupMessageEvent) -> bool:
    if (
        event.sender_chat is not None
        or event.from_.is_bot
        or getattr(event, "edit_date", None) is not None
    ):
        return False
    try:
        member = await current_group_member(bot, event.chat.id, event.from_.id)
    except (TelegramAdapterException, asyncio.TimeoutError, TimeoutError):
        return False
    return bool(
        member is not None and not member.user.is_bot
        and member.status in {"creator", "administrator"}
    )


async def _explicit_file_tools(
    port_args: _NativeTurn, request_text: str,
) -> dict[str, NativeToolBinding] | None:
    """Dedicated file turns cannot fall back to general history or workspace tools."""
    if is_catalog_request(request_text):
        if (query := file_query(request_text)) is None:
            return {}
        from .telegram_group_media_computer_ports import media_computer_bindings

        ports = await media_computer_bindings(**port_args, request_text=request_text)
        only = ports.get(query.tool)
        return {query.tool: only} if only is not None and await only.available() else {}
    if named_document(request_text):
        from .telegram_group_file_proposals import file_proposal_bindings

        ports = file_proposal_bindings(**port_args, request_text=request_text)
        only = ports.get("send_file")
        if only is not None and await only.available():
            return {"send_file": only}
        return {}
    return None


async def enabled_group_bindings(  # noqa: C901, PLR0913
    *,
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    request_text: str,
    group_id: int,
    user_id: int,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    session_factory: Callable[[], AbstractAsyncContextManager[Any]],
) -> dict[str, NativeToolBinding]:
    port_args = _NativeTurn(
        bot=bot,
        event=event,
        incoming=incoming,
        group_id=group_id,
        user_id=user_id,
        bot_id=bot_id,
        allowed=allowed,
    )
    explicit_files = await _explicit_file_tools(port_args, request_text)
    if explicit_files is not None:
        return explicit_files
    candidates = business_bindings(
        request_text=request_text,
        incoming=incoming,
        group_id=group_id,
        user_id=user_id,
        allowed=allowed,
        session_factory=session_factory,
        web_admin=partial(_web_admin, bot, event),
    )
    if os.getenv("TELEGRAM_GROUP_AGENT_READ_TOOLS") == "1":
        from .telegram_group_member_list import member_list_bindings

        candidates.update(await member_list_bindings(
            **port_args, request_text=request_text, session_factory=session_factory,
        ))
    if (
        os.getenv("TELEGRAM_GROUP_AGENT_STICKERS") == "1"
        or os.getenv("TELEGRAM_GROUP_AGENT_SANDBOX") == "1"
    ):
        from .telegram_group_media_computer_ports import media_computer_bindings

        candidates.update(
            await media_computer_bindings(**port_args, request_text=request_text)
        )
    if os.getenv("TELEGRAM_GROUP_AGENT_SANDBOX_FILE_PROPOSALS") == "1":
        from .telegram_group_file_proposals import file_proposal_bindings

        candidates.update(
            file_proposal_bindings(**port_args, request_text=request_text)
        )
    if os.getenv("TELEGRAM_GROUP_AGENT_PROFILE_TOOLS") == "1":
        from .telegram_group_profile_tools import profile_bindings

        candidates.update(profile_bindings(**port_args, request_text=request_text))
    if os.getenv("TELEGRAM_GROUP_AGENT_SCHEDULE_TOOLS") == "1":
        from .telegram_group_schedule_tools import schedule_bindings

        candidates.update(schedule_bindings(**port_args))
    if os.getenv("TELEGRAM_GROUP_MANAGE") == "1":
        from .telegram_group_admin_bindings import admin_bindings

        candidates.update(await admin_bindings(**port_args))
    grants = {}
    bindings = {}
    for name, port in candidates.items():
        if port.available not in grants:
            grants[port.available] = await port.available()
        if grants[port.available]:
            bindings[name] = port
    return bindings
