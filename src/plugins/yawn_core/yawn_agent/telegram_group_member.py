"""The exact-room membership lookup shared by Telegram group reader ports."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.model import ChatMember

_MEMBER_TIMEOUT = 5.0


async def current_group_member(
    bot: Bot, chat_id: int, user_id: int
) -> ChatMember | None:
    member = await asyncio.wait_for(
        bot.get_chat_member(chat_id=chat_id, user_id=user_id), timeout=_MEMBER_TIMEOUT
    )
    if member.user.id != user_id:
        return None
    if member.status in {"creator", "administrator", "member"} or (
        member.status == "restricted" and member.is_member
    ):
        return member
    return None
