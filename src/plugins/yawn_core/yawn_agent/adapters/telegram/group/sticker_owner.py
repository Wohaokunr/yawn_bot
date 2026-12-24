# ruff: noqa: TID252
"""Room/member scoped projections of QQ sticker self-service and native reactions."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.yawn_agent.private.sticker_tool import _safe_search_label
from src.plugins.yawn_core.yawn_agent.stickers import (
    library as sticker_library,
)
from src.plugins.yawn_core.yawn_agent.stickers import (
    policy as sticker_policy,
)
from src.plugins.yawn_core.yawn_agent.stickers import (
    self_service as sticker_self_service,
)
from src.plugins.yawn_core.yawn_agent.tools.execution import (
    NativeToolBinding,
    ToolHandlerResult,
)

from ..private.attachment_export import _original
from ..private.auto_sticker import _scope_state
from ..private.sticker_tool_send import sticker_owner_request
from .member import current_group_member
from .stickers import STICKERS, _closed, _root, _state_path

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext

_REACT = re.compile(r"(给我这条消息|给我引用的消息)回应[：:]\s*([👍👎❤🔥👏🎉😁])️?")
_CLEAR = "撤销我引用消息的回应"


async def owner_bindings(  # noqa: C901, PLR0913, PLR0911, PLR0915 - exact bound command
    bot: Bot,
    event: GroupMessageEvent,
    *,
    group: int,
    owner: int,
    request: str,
    allowed: Callable[[], Awaitable[bool]],
    require_context: Callable[[ToolExecutionContext], None],
) -> dict[str, NativeToolBinding]:
    if (
        not isinstance(event, GroupMessageEvent)
        or not _original(event)
        or getattr(event, "edit_date", None) is not None
    ):
        return {}
    room = event.chat.id
    actor = event.from_.id
    used = False

    async def grant() -> bool:
        if os.getenv(STICKERS) != "1" or not await allowed():
            return False
        policy = sticker_policy.effective_settings(group)
        try:
            person = await current_group_member(bot, room, actor)
        except (TelegramAdapterException, TimeoutError):
            return False
        return (
            policy.enabled
            and policy.group_open(group)
            and person is not None
            and not person.user.is_bot
            and await allowed()
            and os.getenv(STICKERS) == "1"
        )

    async def available() -> bool:
        return not used and await grant()

    if (reaction := _REACT.fullmatch(request)) or request == _CLEAR:
        from src.yawn_telegram_adapter import Adapter

        quoted = event.reply_to_message
        target = event.message_id
        if not reaction or reaction[1] == "给我引用的消息":
            if (
                not isinstance(quoted, GroupMessageEvent)
                or not _original(quoted)
                or quoted.from_.id != actor
                or quoted.chat.id != room
                or quoted.from_.is_bot
                or not 0 < quoted.message_id < event.message_id
            ):
                return {}
            target = quoted.message_id
        emoji = reaction[2] if reaction else None
        fields: dict[str, Any] = {
            "message_id": target,
            "emoji_id": str(ord(emoji)) if emoji else "0",
        }
        if emoji is None:
            fields["remove"] = True
        adapter = bot.adapter
        if not isinstance(adapter, Adapter):
            return {}

        async def apply(
            args: dict[str, Any], context: ToolExecutionContext
        ) -> ToolHandlerResult:
            nonlocal used
            require_context(context)
            if args != fields or not await available() or used:
                raise _closed()
            used = True
            try:
                confirmed = await adapter.set_guarded_group_reaction(
                    bot,
                    chat_id=room,
                    message_id=target,
                    emoji=emoji,
                    before_attempt=grant,
                )
            except (
                TelegramAdapterException,
                TelegramOutboundAuthorizationError,
                TimeoutError,
            ):
                confirmed = False
            return ToolHandlerResult(
                {
                    "ok": confirmed,
                    "confirmed": confirmed,
                    "removed": confirmed and emoji is None,
                }
            )

        return {
            "react_to_message": NativeToolBinding(
                available,
                apply,
                fields=frozenset(fields),
                property_overrides={
                    key: {
                        "type": {int: "integer", str: "string", bool: "boolean"}[
                            type(value)
                        ],
                        "enum": [value],
                    }
                    for key, value in fields.items()
                },
                platform_description="只对本条或本人引用的本群消息按原话设置或撤销原生回应。只用本轮已绑定的参数。",
            )
        }

    if not request.startswith("本群"):
        return {}
    expected = sticker_owner_request(request.removeprefix("本群"))
    if not expected or expected["action"] in {"steal", "stats"}:
        return {}
    if expected["action"] == "mine":
        expected["action"] = "list"
    root = _root(int(bot.self_id), room)
    path = _state_path(root)
    if path is None or not sticker_library.scoped_sticker_intake_ready(root):
        return {}
    state, lock = _scope_state(path)

    async def handle(
        args: dict[str, Any], context: ToolExecutionContext
    ) -> ToolHandlerResult:
        nonlocal used
        require_context(context)
        async with lock:
            if args != expected or not await available() or _state_path(root) != path:
                raise _closed()
            used = True
            scope = await asyncio.to_thread(
                sticker_library.ScopedStickerOwner.read,
                root,
                group_owner=(group, owner),
            )
            scope = replace(
                scope,
                collected=tuple(
                    item
                    for item in scope.collected
                    if _safe_search_label(item.name, item)
                ),
            )
            if not await grant() or _state_path(root) != path:
                raise _closed()
            action = args["action"]
            if action == "list":
                result = sticker_self_service.list_own(
                    owner, group, scope=scope, scoped_stats=state.stats()
                )
            elif action == "rename":
                result = sticker_self_service.rename_own(
                    owner, group, args["name"], args["new_name"], scope=scope
                )
            elif action == "remove":
                result = sticker_self_service.remove_own(
                    owner, group, args["name"], scope=scope
                )
            else:
                result = sticker_self_service.protect(
                    owner, on=action == "protect", scope=scope
                )
            if not await grant():
                raise _closed()
            return ToolHandlerResult(result)

    return {
        "my_stickers": NativeToolBinding(
            available,
            handle,
            fields=frozenset(expected),
            options={key: (value,) for key, value in expected.items()},
            platform_description="仅处理本人明确指定的本群本人收藏，不认领未标明来源的旧素材。",
        )
    }
