# ruff: noqa: TID252, TRY003
from __future__ import annotations

from typing import Any

from ...adapters.qq.capabilities import probe_group_capabilities
from ...context.models import now_beijing
from ...runtime.log import dbg_exc
from ..execution import ToolExecutionContext, ToolHandlerResult
from ..support import (
    _compact_essence,
    _compact_group_info,
    _compact_group_member,
    _compact_onebot_message,
    _opted_out_user_ids,
    _payload_list,
    _require_known_message,
    _tool_result_limit,
    readable_time,
)

FAMILY = "history"
_MAX_RECENT_MESSAGE_COUNT = 30
NAMES = frozenset(
    [
        "get_group_info",
        "get_message",
        "get_recent_group_messages",
        "list_essence_messages",
        "list_muted_members",
        "get_group_honor",
    ]
)


def project_muted_members(
    rows: list[Any], limit: int, *, partial: bool = False,
) -> dict[str, Any]:
    items = []
    for item in rows[:limit]:
        if not isinstance(item, dict):
            continue
        member = _compact_group_member(item)
        stamp = item.get("shut_up_timestamp")
        if stamp is not None:
            member["muted_until"] = readable_time(stamp) or stamp
        if partial:
            member.pop("user_id", None)
        items.append(member)
    return {
        "items": items, "count": len(items), **({"partial": True} if partial else {}),
    }


def _sender_id(compact: dict[str, Any]) -> int | None:
    try:
        return int(compact.get("user_id") or 0) or None
    except (TypeError, ValueError):
        return None


async def _recent_messages(
    context: ToolExecutionContext, scan: int, *, unfiltered_count: int | None
) -> list[dict[str, Any]]:
    reader = context.native_group_reader
    if reader is not None:
        if reader.recent_messages is None:
            raise PermissionError("当前群未开放历史查询")
        return await reader.recent_messages(scan)
    raw = await context.bot.call_api(
        "get_group_msg_history", group_id=context.group_id, count=scan
    )
    rows = _payload_list(raw, "messages", "message_list", "items")
    if not rows and not isinstance(raw, (list, dict)):
        raise ValueError("群历史消息响应格式错误")
    opted_out = await _opted_out_user_ids(context.session, context.group_id)
    if unfiltered_count is not None:
        rows = rows[-unfiltered_count:]
    compact = (_compact_onebot_message(row) for row in rows if isinstance(row, dict))
    return [row for row in compact if _sender_id(row) not in opted_out]


async def handle(  # noqa: C901, PLR0912, PLR0915
    name: str, args: dict[str, Any], context: ToolExecutionContext
) -> ToolHandlerResult:
    bot = context.bot
    group_id = context.group_id
    session = context.session
    now_beijing()
    if name == "get_group_info":
        if context.native_group_reader is not None:
            raw = await context.native_group_reader.group_info()
            return ToolHandlerResult(
                {**_compact_group_info(raw), "bot_role": context.capabilities.role}
            )
        result = _compact_group_info(
            await bot.call_api("get_group_info", group_id=group_id)
        )
        try:
            # 带上机器人在本群的身份，模型据此判断能不能承诺管理动作。
            live = await probe_group_capabilities(bot, group_id)
        except Exception:  # noqa: BLE001
            dbg_exc(f"群 {group_id} get_group_info 读取机器人身份失败(忽略)")
        else:
            result["bot_role"] = live.role
    elif name == "get_message":
        target_message_id = int(args["message_id"])
        if context.native_group_reader is not None:
            # Telegram has no get-message API. A known ID is only resolvable
            # inside the exact Bot/room/consenting-member history window.
            visible = await _recent_messages(
                context, _MAX_RECENT_MESSAGE_COUNT, unfiltered_count=None
            )
            for row in visible:
                if row["message_id"] == target_message_id:
                    return ToolHandlerResult(row)
            raise LookupError("当前群的已授权历史中没有这条消息")
        await _require_known_message(session, group_id, target_message_id)
        raw_message = await bot.call_api("get_msg", message_id=target_message_id)
        if (
            isinstance(raw_message, dict)
            and raw_message.get("group_id") is not None
            and int(raw_message["group_id"]) != int(group_id)
        ):
            raise PermissionError("消息不属于当前群")
        result = _compact_onebot_message(raw_message)
        if _sender_id(result) in await _opted_out_user_ids(session, group_id):
            raise PermissionError("该成员已退出 Agent 记忆，无法读取其消息")
    elif name == "get_recent_group_messages":
        try:
            count = int(args.get("count") or 10)
        except (TypeError, ValueError) as exc:
            raise ValueError("count 必须是整数") from exc
        if count < 1 or count > _MAX_RECENT_MESSAGE_COUNT:
            raise ValueError("count 必须在 1~30 之间")
        scan = (
            _MAX_RECENT_MESSAGE_COUNT
            if args.get("user_id") is not None or args.get("keyword")
            else count
        )
        filter_user = args.get("user_id")
        keyword = str(args.get("keyword") or "").strip().casefold()
        messages = await _recent_messages(
            context,
            scan,
            unfiltered_count=count if filter_user is None and not keyword else None,
        )
        compact_messages = []
        # 过滤时扫描整个返回窗口再取最近 count 条，否则过滤后常常一条不剩。
        for compact in messages:
            sender = _sender_id(compact)
            if filter_user is not None and sender != int(filter_user):
                continue
            if keyword and keyword not in str(compact.get("text") or "").casefold():
                continue
            compact_messages.append(compact)
        compact_messages = compact_messages[-count:]
        result = {"items": compact_messages, "count": len(compact_messages)}
    elif name == "list_essence_messages":
        raw_essence = await bot.call_api("get_essence_msg_list", group_id=group_id)
        essence_items = _payload_list(raw_essence, "items", "messages", "list")
        limit = _tool_result_limit(args, default=20, maximum=30)
        result = [
            _compact_essence(item)
            for item in essence_items[:limit]
            if isinstance(item, dict)
        ]
    elif name == "list_muted_members":
        limit = _tool_result_limit(args, default=30, maximum=50)
        raw_muted = await bot.call_api("get_group_shut_list", group_id=group_id)
        muted_items = _payload_list(raw_muted, "items", "members", "list")
        result = project_muted_members(muted_items, limit)
    elif name == "get_group_honor":
        honor_type = str(args.get("type") or "all")
        raw_honor = await bot.call_api(
            "get_group_honor_info", group_id=group_id, type=honor_type
        )
        if not isinstance(raw_honor, dict):
            raise ValueError("群荣誉响应格式错误")
        honor_result: dict[str, Any] = {"group_id": raw_honor.get("group_id")}
        for key in (
            "current_talkative",
            "talkative_list",
            "performer_list",
            "legend_list",
            "strong_newbie_list",
            "emotion_list",
        ):
            value = raw_honor.get(key)
            if isinstance(value, dict):
                honor_result[key] = _compact_group_member(value)
            elif isinstance(value, list):
                honor_result[key] = [
                    _compact_group_member(item)
                    for item in value[:20]
                    if isinstance(item, dict)
                ]
        result = {
            key: value
            for key, value in honor_result.items()
            if value not in (None, [], {})
        }
    else:
        raise ValueError(f"{FAMILY} handler 不支持工具: {name}")
    return ToolHandlerResult(result)
