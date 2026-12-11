"""One literal private sticker send through the existing QQ tool dispatcher."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .private_delivery import OutItem
from .private_tools import TOOLS_BY_NAME, ScopedPrivateLeaf
from .telegram_private_auto_sticker import TelegramAutoSticker
from .tool_args import ERROR_PERMISSION, ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from .private_tools import PrivateToolContext
    from .telegram_private_history import TelegramTextHistoryKey

_SEND = re.compile(
    r"(?:请)?(?:帮我)?(?:给我)?发(?:送)?(?:一(?:个|张)|个|张)?(?:我的)?"
    r"表情(?:包)?[ \t:：]+([^\r\n]{1,24})"
)


def explicit_private_sticker_send(text: str) -> str | None:
    match = _SEND.fullmatch(text.strip())
    query = match[1].strip() if match is not None else ""
    return query if query and query.isprintable() else None


async def private_sticker_send_leaf(
    bot: Bot,
    event: PrivateMessageEvent,
    scope: TelegramTextHistoryKey,
    query: str,
    allowed: Callable[[], Awaitable[bool]],
) -> tuple[ScopedPrivateLeaf, ...]:
    if not await allowed():
        return ()
    sender = TelegramAutoSticker(scope)
    if not await asyncio.to_thread(sender.offer_explicit, query):
        return ()
    view = replace(
        TOOLS_BY_NAME["stickers"],
        description="只发送本轮本人明确指定的一个已批准表情；报告实际发送结果。",
        properties={
            "action": {"type": "string", "enum": ["send"]},
            "name": {"type": "string", "enum": [query]},
        },
        required=("action", "name"),
        writes=True,
    )

    async def run(args: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:
        if (
            args != {"action": "send", "name": query}
            or ctx.bot_id != scope.bot_id
            or ctx.user_id != scope.actor.storage_user_id
        ):
            raise ToolError("只能发送本轮本人指定的表情。", code=ERROR_PERMISSION)
        receipt = await sender.send(bot, event, OutItem("sticker", query), allowed)
        return {"sent": receipt.status == "confirmed", "status": receipt.status}

    return (ScopedPrivateLeaf(view, run),)
