"""Bind the registered group tools to the same local services as Telegram commands."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core import affinity_store
from src.plugins.yawn_core.affinity_policy import load_policy
from src.plugins.yawn_core.checkin_service import perform_checkin
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.group_gifts import (
    GroupGiftRequest,
    group_gift,
    group_gift_offer,
)
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.tools.execution import (
    NativeToolBinding,
    ToolHandlerResult,
)
from src.plugins.yawn_core.yawn_agent.tools.handlers.affinity import (
    group_eligibility,
    group_moment,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext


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


def _unique_search_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(items) != len(dict(items)):
        raise ValueError
    return dict(items)


def _search_grant(text: str) -> tuple[dict[str, Any], frozenset[str]]:
    """Only native, exact JSON can opt in to more than a plain query/count."""
    from src.plugins.yawn_core.yawn_agent.tools.args import validate_tool_arguments
    from src.plugins.yawn_core.yawn_agent.tools.registry import TOOL_BY_NAME

    limited = frozenset({"query", "count"})
    match = _SEARCH.fullmatch(text)
    if not match:
        return {}, limited
    source = match[1].strip()
    if not source.startswith("{"):
        return {"query": source}, limited
    spec = TOOL_BY_NAME["web_search"]
    try:
        data = json.loads(source, object_pairs_hook=_unique_search_fields)
        clean = validate_tool_arguments(spec.name, spec.properties, spec.required, data)
        if clean != data or any(
            not isinstance(site, str) or not site.strip()
            or len(site) > spec.properties["exclude_sites"]["items"]["maxLength"]
            for site in clean.get("exclude_sites", ())
        ):
            return {}, limited
    except (ValueError, RecursionError):
        return {}, limited
    return clean, frozenset(clean)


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
    current: Callable[[], Awaitable[bool]]


async def _checkin(
    actor: _Actor,
    name: str,
    args: dict[str, Any],
    ctx: ToolExecutionContext,
) -> ToolHandlerResult:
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
        return await _affinity_view(actor, str(args.get("view") or "overview"), ctx)

    if name == "affinity_moment":
        with affinity_store.user_files(user_id, incoming.sender):
            return await group_moment(
                db, user_id, args, group_id=group_id, now=now_beijing()
            )

    return await _affinity_action(actor, args, ctx)


async def _affinity_view(
    actor: _Actor, requested: str, ctx: ToolExecutionContext
) -> ToolHandlerResult:
    from src.plugins import yawn_telegram_affinity as group

    db = ctx.session
    group_id, user_id = actor.ids
    personal_view = {
        "gifts": "查看我的本群送礼资格|看看我在本群能送什么",
        "shop": "查看我的本群兑换资格|看看我在本群能兑换什么",
        "perks": "查看我的本群好感权益|看看我的本群权益",
    }.get(requested)
    if personal_view and _self_command(actor.request, personal_view):
        if actor.incoming.forwarded or not await actor.current():
            raise PermissionError("当前成员查看资格已变更")
        if requested == "gifts":
            gift = GroupGiftRequest(
                group_id, user_id, int(actor.incoming.message_id), now_beijing()
            )
            result = await group_gift_offer(db, gift, load_policy())
        else:
            result = await group_eligibility(db, user_id, group_id, requested)
        if not await actor.current():
            raise PermissionError("当前成员查看资格已变更")
        return ToolHandlerResult(result)
    view = _VIEWS[requested]
    if view in group._PUBLIC_GROUP_VIEWS:
        text = group._PUBLIC_GROUP_VIEWS[view]()
    elif view == "送礼":
        gift = GroupGiftRequest(
            group_id, user_id, int(actor.incoming.message_id), now_beijing()
        )
        text = await group_gift(db, gift, "", load_policy())
    else:
        member = await db.get(UserGroup, actor.ids)
        text = await group._member_affinity_action(db, member, (view, view, ""))
        if requested in {"quests", "weekly"} and f"/{view} 领取" in text:
            text += f"\n要先预览本群奖励，可发送 /{view} 准备领取，再回复预览确认。"
    return ToolHandlerResult(text)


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
    if (
        incoming.forwarded or member is None or not member.is_active
        or not await actor.current()
    ):
        raise PermissionError("当前群操作未获本人授权")
    action = args["action"]
    item = str(args.get("item") or "").strip()
    if action in {"buy", "gift"}:
        count = int(args.get("count", 1))
        argument = f"{item} {count}"
        verb = "兑换" if action == "buy" else "送礼"
        if not item or item == "资格" or not (
            _self_command(request_text, verb, argument)
            or (count == 1 and _self_command(request_text, verb, item))
        ):
            raise PermissionError("请本人明确说明本群道具和数量")
        if action == "buy":
            with affinity_store.user_files(user_id, incoming.sender):
                text = await group._group_buy(
                    db, user_id, group_id, argument, commit=False
                )
        else:
            text = await group_gift(db, gift, argument, load_policy())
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


def telegram_web_status(result: ToolHandlerResult) -> ToolHandlerResult:
    """Project local role-scoped status; never disclose global usage or charges."""
    public = {
        "provider", "available", "fetch_enabled", "results_per_search",
        "per_turn_limit", "operators", "today", "full_content", "quota",
    }
    payload = {k: v for k, v in result.result.items() if k in public}
    if "full_content" in payload and not payload.get("fetch_enabled"):
        payload["full_content"] = False
    if "quota" in payload:
        allowed = {
            "group_used", "group_limit", "member_used", "member_limit", "member_left",
        }
        payload["quota"] = {
            k: v for k, v in payload["quota"].items() if k in allowed
        }
    return ToolHandlerResult(payload)


def business_bindings(  # noqa: C901, PLR0913 - each original family has its own live grant
    *,
    incoming: IncomingMessage,
    request_text: str,
    group_id: int,
    user_id: int,
    allowed: Callable[[], Awaitable[bool]],
    session_factory: Callable[[], AbstractAsyncContextManager[Any]],
    web_admin: Callable[[], Awaitable[bool]] | None = None,
) -> dict[str, NativeToolBinding]:

    from src.plugins.yawn_core.yawn_agent.tools.handlers import web
    from src.plugins.yawn_core.yawn_agent.web_search import policy as web_search_policy

    search_grant, search_fields = _search_grant(request_text)

    async def checkin_allowed() -> bool:
        if (
            os.getenv("TELEGRAM_GROUP_AGENT_CHECKIN_TOOLS") != "1"
            or not await allowed()
        ):
            return False
        async with session_factory() as db:
            return await check_feature_permission(user_id, group_id, "checkin", db)

    async def web_authorization(name: str) -> tuple[bool, bool]:
        if (
            incoming.forwarded or os.getenv("TELEGRAM_GROUP_AGENT_WEB_TOOLS") != "1"
            or not await allowed()
        ):
            return False, False
        reason = web_search_policy.exposure_reason(group_id, actor_is_admin=False)
        is_admin = False
        if reason == "actor_not_admin" and web_admin is not None:
            is_admin = await web_admin()
            reason = web_search_policy.exposure_reason(
                group_id, actor_is_admin=is_admin,
            )
        settings = web_search_policy.load_settings()
        needs_content = name == "web_search" and search_grant.get("include_content")
        if needs_content and not (
            settings.fetch_enabled and settings.allow_full_content
        ):
            return False, is_admin
        return reason is None and (
            name != "web_fetch" or settings.fetch_enabled
        ), is_admin

    async def web_allowed(name: str) -> bool:
        decision, _ = await web_authorization(name)
        return decision

    async def public_web(
        name: str, args: dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolHandlerResult:
        if (ctx.group_id, ctx.actor_user_id) != (group_id, user_id):
            raise PermissionError("联网工具仅适用于发言人所在群的当前回合")
        permitted, is_admin = await web_authorization(name)
        if not permitted:
            raise PermissionError("当前群联网工具未获授权")
        if name == "web_search":
            if (
                not search_grant or args.keys() - search_fields
                or any(args.get(k) != v for k, v in search_grant.items())
            ):
                raise PermissionError("只会把发言人明确提供的搜索词发给搜索服务")
        elif name == "web_fetch":
            target = args["target"]
            explicit = _OPEN.fullmatch(request_text)
            if target not in ctx.ledger.web_refs and (
                not explicit or explicit[1] != target
            ):
                raise PermissionError("只能读取本人明确指定的网址或本次搜索返回的条目")
        async def current() -> bool:
            return await web_allowed(name)

        result = await web.handle(
            name, args, replace(ctx, actor_can_manage=is_admin), before_call=current,
        )
        if name == "web_search_info":
            if not await current():
                raise PermissionError("当前群联网工具未获授权")
            return telegram_web_status(result)
        return result

    actor = _Actor(incoming, request_text, (group_id, user_id), checkin_allowed)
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
            ("affinity_moment", {}),
        )
    }
    ports.update(
        {
            name: NativeToolBinding(
                partial(web_allowed, name),
                partial(public_web, name),
                fields=search_fields if name == "web_search" else None,
            )
            for name in web.NAMES
        }
    )
    return ports
