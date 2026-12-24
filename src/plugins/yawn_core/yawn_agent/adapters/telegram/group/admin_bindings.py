# ruff: noqa: TID252
"""Bind the original QQ tool schemas to human-confirmed Telegram group proposals."""

import os
import re
import time
from dataclasses import replace
from typing import Any

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.message import IncomingMessage
from src.plugins.yawn_core.yawn_agent.group import group_manage
from src.plugins.yawn_core.yawn_agent.group.trigger import EXPLICIT_WAKE_WORDS
from src.plugins.yawn_core.yawn_agent.tools.handlers.history import (
    project_muted_members,
)
from src.yawn_telegram_adapter import Adapter

from .business_tools import addressed_request
from .manage import (
    _PENDING,
    _SWITCH,
    MODEL_COMMANDS,
    _admission,
    _from_command,
    _model_pending,
    _model_request,
    _Native,
    _original,
    _Preview,
    _Request,
    _run,
    list_native_mutes,
)
from .notices import TelegramNotices

_DIRECT = r"(?:请|帮我)?(?:在)?(?:本群)?"
_WHOLE = re.compile(_DIRECT + r"(开启|关闭|解除)(?:本群)?全员禁言[。！!]?$")
_RECALL = re.compile(_DIRECT + r"(?:撤回|删除)(?:这条|该|引用的)(?:成员)?消息[。！!]?$")
_MUTE_LIST = re.compile(
    r"(?:请|帮我)?(?:查看|列出)?(?:本群)?(?:禁言列表|谁被禁言)[。？?]?"
)


async def admin_bindings(  # noqa: C901, PLR0913, PLR0915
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

    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolHandlerResult,
    )

    adapter = bot.adapter
    if not isinstance(adapter, Adapter):
        return {}
    from ..private.relay import group_bridge_bindings

    bridges = await group_bridge_bindings(bot, event, incoming, allowed)
    if os.getenv(_SWITCH) != "1":
        return bridges
    keys = (user_id, group_id, bot_id)
    direct = addressed_request(
        incoming.text,
        (f"@{bot.username}" if bot.username else "", *EXPLICIT_WAKE_WORDS),
    )
    whole = _WHOLE.fullmatch(direct)
    recall = _from_command(bot, event, "/撤回成员消息", "")
    member_message = (
        recall.native_message if _RECALL.fullmatch(direct) else None
    )

    def binding(name: str) -> Any:  # noqa: C901
        async def permitted() -> bool:
            if not await allowed():
                return False
            async with get_session() as db:
                admitted = await _admission(bot, event, incoming, db)
                if admitted != keys:
                    return False
                req = replace(
                    _from_command(bot, event, MODEL_COMMANDS[name], ""),
                    agent_tool=name,
                )
                try:
                    access = await _Native(bot, event, incoming, db, keys, req).access()
                except (group_manage.ManageError, TelegramAdapterException, ValueError):
                    return False
                return group_manage.action_block_reason(access, req.action) is None

        async def propose(args: dict[str, Any], context: Any) -> ToolHandlerResult:  # noqa: ARG001
            if not await permitted():
                raise PermissionError("本群不允许此操作。")
            if name == "set_whole_group_mute" and (
                not whole or args.get("enable") is not (whole[1] == "开启")
            ):
                raise PermissionError("全员禁言开关与本次请求不符。")
            # Retain the original registry name through the native confirmation.
            request = replace(_model_request(bot, event, name, args), agent_tool=name)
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
                verify_sent_text=True,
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
            allows_owner_only_proposal=name == "set_special_title",
            platform_description={
                "set_special_title": "预览设可编辑管理员头衔，须本人引用确认。",
                "recall_message": "撤回引用的普通成员消息，须本人引用确认。",
                "set_whole_group_mute": "预览默认发言开关；只恢复本 Bot 所存权限。",
            }.get(name),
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
            else ({"message_id": {"type": "integer", "enum": [member_message]}}
                  if name == "recall_message" else {}),
        )

    async def may_read() -> bool:
        if _original(event) is None or not await allowed():
            return False
        async with get_session() as db:
            return (
                await _admission(bot, event, incoming, db) == keys
                and group_manage.policy_for(group_id, strict=True)["enabled"]
            )

    async def may_list_mutes() -> bool:
        if not await may_read():
            return False
        async with get_session() as db:
            try:
                native = _Native(bot, event, incoming, db, keys, _Request("mute", ""))
                await native.access()
            except (group_manage.ManageError, TelegramAdapterException):
                return False
        return True

    async def read_mutes(args: dict[str, Any], _: Any) -> ToolHandlerResult:
        async with get_session() as db:
            native = _Native(bot, event, incoming, db, keys, _Request("mute", ""))
            rows = await list_native_mutes(native)
        if not await may_list_mutes():
            raise PermissionError("本群查询权限已失效。")
        return ToolHandlerResult(
            project_muted_members(rows, args.get("limit", 30), partial=True)
        )

    notices = TelegramNotices(
        bot, adapter, event.chat.id, group_id, event.message_id, may_read
    )
    title_target = _from_command(bot, event, "/群头衔", "").native_target
    return {
        **bridges,
        **{
            name: binding(name) for name in MODEL_COMMANDS
            if (name != "set_special_title" or title_target is not None)
            and (name != "recall_message" or member_message is not None)
            and (name != "set_whole_group_mute" or whole is not None)
        },
        "list_group_notices": NativeToolBinding(may_read, notices.read_tool),
        **(
            {"list_muted_members": NativeToolBinding(
                may_list_mutes, read_mutes,
                platform_description="只查本 Bot 在本群仍有效的有限禁言记录。",
            )}
            if _MUTE_LIST.fullmatch(direct) else {}
        ),
    }
