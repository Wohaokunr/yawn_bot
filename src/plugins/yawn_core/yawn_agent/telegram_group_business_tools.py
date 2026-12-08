"""Bind the registered group tools to the same local services as Telegram commands."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core import affinity_store
from src.plugins.yawn_core.affinity_policy import load_policy
from src.plugins.yawn_core.checkin_service import perform_checkin
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.group_gifts import GroupGiftRequest, group_gift
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.command import CommandActor

from .context import now_beijing
from .tool_execution import NativeToolBinding, ToolHandlerResult

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .tool_execution import ToolExecutionContext


_VIEWS = {
    "overview": "好感",
    "perks": "好感权益",
    "gifts": "送礼",
    "shop": "好感商店",
    "quests": "好感任务",
    "bond": "好感回忆",
    "weekly": "周任务",
    "badges": "羁绊徽章",
}
_ACTIONS = ("gift", "buy", "nickname", "interact", "fortune")
_SEARCH = re.compile(
    r"(?:请|帮我)?(?:搜索|搜一下|查网页|search)\s*[:：]?\s*(\S.*)$",
    re.IGNORECASE,
)
_OPEN = re.compile(
    r"(?:请|帮我)?(?:打开|查看网页|读取网页|open)\s*[:：]?\s*(https?://\S+)$",
    re.IGNORECASE,
)


def _self_command(text: str, verbs: str, arguments: str = "") -> bool:
    """Require a direct request, never a quoted command or implied target."""
    suffix = r"\s*" + re.escape(arguments) if arguments else ""
    return (
        re.fullmatch(
            r"/?(?:请|帮我|替我)?(?:" + verbs + ")" + suffix + r"[！!。]?", text
        )
        is not None
    )


def addressed_request(text: str, addresses: tuple[str, ...]) -> str:
    """Only remove this Bot's real mention/wakeup at the start of this message."""
    value = text.strip()
    for address in sorted(filter(None, addresses), key=len, reverse=True):
        if value.casefold().startswith(address.casefold()):
            return value[len(address) :].lstrip(" ，,：:\t\n")
    return value


@dataclass(frozen=True)
class _Actor:
    incoming: IncomingMessage
    request: str
    ids: tuple[int, int]


async def _checkin(
    actor: _Actor,
    name: str,
    args: dict[str, Any],
    ctx: ToolExecutionContext,
) -> ToolHandlerResult:
    from src.plugins import yawn_telegram_affinity as group
    from src.plugins.yawn_core.telegram_group import _checkin_status, _Context

    db = ctx.session
    incoming, request_text = actor.incoming, actor.request
    group_id, user_id = actor.ids
    if name == "get_my_checkin":
        current = _Context(
            db, CommandActor(incoming.sender, incoming.chat), user_id, group_id
        )
        return ToolHandlerResult(await _checkin_status(current, ""))
    if name == "checkin_for_me":
        if not _self_command(request_text, "签到|打卡|签个到"):
            raise PermissionError("需要发言人本人明确要求在本群签到")
        with affinity_store.user_files(user_id, incoming.sender):
            result = await perform_checkin(db, group_id=group_id, user_id=user_id)
        return ToolHandlerResult(
            {
                "status": result.status,
                "streak_days": result.streak_days,
                "total_days": result.total_days,
            },
            mutated_db=result.ok,
            needs_commit=result.ok,
        )
    if name == "my_affinity":
        member = await db.get(UserGroup, actor.ids)
        gift = GroupGiftRequest(
            group_id, user_id, int(incoming.message_id), now_beijing()
        )
        view = _VIEWS[str(args.get("view") or "overview")]
        if view in group._PUBLIC_GROUP_VIEWS:
            text = group._PUBLIC_GROUP_VIEWS[view]()
        elif view == "送礼":
            text = await group_gift(db, gift, "", load_policy())
        else:
            text = await group._member_affinity_action(db, member, (view, view, ""))
        return ToolHandlerResult(text)

    return await _affinity_action(actor, args, ctx)


async def _affinity_action(
    actor: _Actor,
    args: dict[str, Any],
    ctx: ToolExecutionContext,
) -> ToolHandlerResult:
    from src.plugins import yawn_telegram_affinity as group

    db = ctx.session
    incoming, request_text = actor.incoming, actor.request
    group_id, user_id = actor.ids
    member = await db.get(UserGroup, actor.ids)
    now = now_beijing()
    gift = GroupGiftRequest(group_id, user_id, int(incoming.message_id), now)
    action = args["action"]
    item = str(args.get("item") or "").strip()
    if action in {"buy", "gift"}:
        count = int(args.get("count", 1))
        argument = f"{item} {count}"
        verb = "兑换" if action == "buy" else "送礼"
        if not item or not (
            _self_command(request_text, verb, argument)
            or (count == 1 and _self_command(request_text, verb, item))
        ):
            raise PermissionError("请本人明确说明本群道具和数量")
        with affinity_store.user_files(user_id, incoming.sender):
            text = (
                await group._group_buy(db, user_id, group_id, argument, commit=False)
                if action == "buy"
                else await group_gift(db, gift, argument, load_policy())
            )
    elif action == "nickname":
        nick = str(args.get("nickname") or "").strip()
        if not nick or not _self_command(request_text, "叫我", nick):
            raise PermissionError("群内称呼必须由本人明确提供")
        text = await group._group_nickname(db, member, nick, commit=False)
    elif (
        action == "interact"
        and item in group.perks.INTERACT_COMMANDS
        and _self_command(request_text, re.escape(item))
    ):
        text = group._group_interact(member, item, now)
    elif action == "fortune" and _self_command(request_text, "今日缘分|抽签"):
        text = await group._member_affinity_action(
            db, member, ("今日缘分", "今日缘分", "")
        )
    else:
        raise PermissionError("这个动作未在当前群消息中获准")
    return ToolHandlerResult(text, needs_commit=action in {"gift", "buy", "nickname"})


def business_bindings(  # noqa: C901, PLR0913 - each original family has its own live grant
    *,
    incoming: IncomingMessage,
    request_text: str,
    group_id: int,
    user_id: int,
    allowed: Callable[[], Awaitable[bool]],
    session_factory: Callable[[], AbstractAsyncContextManager[Any]],
) -> dict[str, NativeToolBinding]:

    from . import web_search_policy
    from .tool_handlers import web

    async def checkin_allowed() -> bool:
        if (
            os.getenv("TELEGRAM_GROUP_AGENT_CHECKIN_TOOLS") != "1"
            or not await allowed()
        ):
            return False
        async with session_factory() as db:
            return await check_feature_permission(user_id, group_id, "checkin", db)

    async def web_allowed(name: str) -> bool:
        if os.getenv("TELEGRAM_GROUP_AGENT_WEB_TOOLS") != "1" or not await allowed():
            return False
        return web_search_policy.exposure_reason(
            group_id, actor_is_admin=False
        ) is None and (
            name != "web_fetch" or web_search_policy.load_settings().fetch_enabled
        )

    async def public_web(
        name: str, args: dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolHandlerResult:
        if name == "web_search":
            search = _SEARCH.fullmatch(request_text)
            if (
                not search
                or search[1].strip() != args.get("query")
                or set(args) - {"query", "count"}
            ):
                raise PermissionError("只会把发言人明确提供的搜索词发给搜索服务")
        elif name == "web_fetch":
            target = args["target"]
            explicit = _OPEN.fullmatch(request_text)
            if target not in ctx.ledger.web_refs and (
                not explicit or explicit[1] != target
            ):
                raise PermissionError("只能读取本人明确指定的网址或本次搜索返回的条目")
        result = await web.handle(name, args, ctx)
        if name == "web_search_info":
            return ToolHandlerResult(
                {
                    k: v
                    for k, v in result.result.items()
                    if k
                    in {
                        "provider",
                        "available",
                        "fetch_enabled",
                        "results_per_search",
                        "per_turn_limit",
                    }
                }
            )
        return result

    actor = _Actor(incoming, request_text, (group_id, user_id))
    ports = {
        name: NativeToolBinding(
            checkin_allowed,
            partial(_checkin, actor, name),
            options=options,
        )
        for name, options in (
            ("get_my_checkin", {}),
            ("checkin_for_me", {}),
            ("my_affinity", {"view": tuple(_VIEWS)}),
            ("affinity_action", {"action": _ACTIONS}),
        )
    }
    ports.update(
        {
            name: NativeToolBinding(
                partial(web_allowed, name),
                partial(public_web, name),
                fields=frozenset({"query", "count"}) if name == "web_search" else None,
            )
            for name in web.NAMES
        }
    )
    return ports
