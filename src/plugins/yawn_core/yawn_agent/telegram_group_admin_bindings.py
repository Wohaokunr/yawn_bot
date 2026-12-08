"""Bind the original QQ tool schemas to human-confirmed Telegram group proposals."""

import os
import time
from typing import Any

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.message import IncomingMessage
from src.yawn_telegram_adapter import Adapter

from . import group_manage
from .telegram_group_manage import (
    _MODEL_COMMANDS,
    _PENDING,
    _SWITCH,
    _admission,
    _from_command,
    _model_pending,
    _model_request,
    _Native,
    _original,
    _Preview,
    _run,
)
from .telegram_group_notices import TOOL_FOR_ACTION, TelegramNotices


async def admin_bindings(  # noqa: C901, PLR0913
    *,
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    group_id: int,
    user_id: int,
    bot_id: int,
    allowed: Any,
) -> dict[str, Any]:
    from nonebot_plugin_orm import get_session

    from .tool_execution import NativeToolBinding, ToolHandlerResult

    adapter = bot.adapter
    if not isinstance(adapter, Adapter):
        return {}
    from .telegram_private_relay import group_bridge_bindings

    bridges = await group_bridge_bindings(bot, event, incoming, allowed)
    if os.getenv(_SWITCH) != "1":
        return bridges
    keys = (user_id, group_id, bot_id)

    def binding(name: str) -> Any:  # noqa: C901
        async def permitted() -> bool:
            if not await allowed():
                return False
            async with get_session() as db:
                admitted = await _admission(bot, event, incoming, db)
                if admitted != keys:
                    return False
                req = _from_command(bot, event, _MODEL_COMMANDS[name], "")
                try:
                    access = await _Native(bot, event, incoming, db, keys, req).access()
                except (group_manage.ManageError, TelegramAdapterException, ValueError):
                    return False
                return group_manage.action_block_reason(access, req.action) is None

        async def propose(args: dict[str, Any], context: Any) -> ToolHandlerResult:  # noqa: ARG001
            if not await permitted():
                raise PermissionError("本群不允许此操作。")
            request = _model_request(bot, event, name, args)
            state: dict[str, Any] = {}
            async with get_session() as db:
                text = await _run(bot, event, db, state, request)
            item = state.get(_PENDING)
            if not isinstance(item, _Preview):
                return ToolHandlerResult({"proposed": False, "detail": text})
            text = (
                text.rpartition("？请本人另发")[0]
                + "。请本人回复这条预览并发送 /确认群管；不确认就不会执行。"
            )
            receipt = await adapter.send_guarded_group_agent_text(
                bot,
                chat_id=event.chat.id,
                text=text,
                before_attempt=permitted,
                verify_sent_text=name in TOOL_FOR_ACTION.values(),
            )
            if not receipt or receipt <= event.message_id:
                return ToolHandlerResult(
                    {"proposed": False, "detail": "预览没有发送成功。"}
                )
            for key in [
                k
                for k, (_, pending) in _model_pending.items()
                if pending.expires <= time.monotonic()
            ]:
                del _model_pending[key]
            previous = _model_pending.get(item.scope)
            if not previous or item.message > previous[1].message:
                _model_pending[item.scope] = (receipt, item)
            return ToolHandlerResult(
                {
                    "proposed": True,
                    "executed": False,
                    "requires_user_confirmation": True,
                }
            )

        return NativeToolBinding(
            available=permitted,
            execute=propose,
            propose_only=True,
            fields=frozenset({"content", "pinned"})
            if name == "create_group_announcement"
            else None,
            property_overrides={
                "content": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": group_manage.ANNOUNCE_MAX_CHARS,
                }
            }
            if name == "create_group_announcement"
            else {},
        )

    async def may_read() -> bool:
        if _original(event) is None or not await allowed():
            return False
        async with get_session() as db:
            return (
                await _admission(bot, event, incoming, db) == keys
                and group_manage.policy_for(group_id, strict=True)["enabled"]
            )

    notices = TelegramNotices(
        bot, adapter, event.chat.id, group_id, event.message_id, may_read
    )
    return {
        **bridges,
        **{name: binding(name) for name in _MODEL_COMMANDS},
        "list_group_notices": NativeToolBinding(may_read, notices.read_tool),
    }
