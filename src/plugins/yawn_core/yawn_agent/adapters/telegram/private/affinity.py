"""Explicit Telegram reads over the original personal affinity and status tools."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core import affinity_store
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.yawn_agent.private import services as private_services
from src.plugins.yawn_core.yawn_agent.private.tools import _checkin_status
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_PERMISSION, ToolError
from src.plugins.yawn_core.yawn_agent.tools.handlers.affinity import overview_payload

if TYPE_CHECKING:
    from src.plugins.yawn_core.yawn_agent.private.tools import PrivateToolContext

    from .personal import PersonalTools

_VIEWS = {
    "好感概况": "overview",
    "好感权益": "perks",
    "送礼额度": "gifts",
    "好感礼物": "gifts",
    "好感商店折扣": "shop",
    "好感任务": "quests",
    "每日好感任务": "quests",
    "好感羁绊": "bond",
    "好感周任务": "weekly",
    "羁绊徽章": "badges",
}
_STATUS = {
    "好感进度": "affinity_progress",
    "好感来源": "affinity_sources",
    "好感变化": "affinity_history",
    "好感记录": "affinity_history",
    "好感等级": "relationship",
    "绑定群": "groups",
    "绑定群签到排名": "board",
    "绑定群签到概况": "overview",
}
_GROUP = {"board", "groups", "overview"}
_ROOM = re.compile(r"群=(-[1-9][0-9]{0,15})(?:\s+|[：:])(.+)")


def select_room(text: str) -> tuple[int | None, str]:
    """Only the original user's message can supply a room, not tool arguments."""
    if match := _ROOM.fullmatch(text.strip()):
        return int(match[1]), match[2].strip()
    return None, text.strip()


_REQUEST = re.compile(r"(?:请|帮我)?(?:查询|查看|看看)我的([^\s。？！?!]+)[。？！?!]?")


def requested_view(owner: PersonalTools) -> tuple[str, str] | None:
    if not (
        owner.same_inbox()
        and owner.organizer_original
        and owner.enrolled()
        and (match := _REQUEST.fullmatch(select_room(owner.text)[1]))
    ):
        return None
    if select_room(owner.text)[0] is not None and _STATUS.get(match[1]) not in _GROUP:
        return None
    if action := _VIEWS.get(match[1]):
        return "affinity", action
    if (view := _STATUS.get(match[1])) and (
        view not in _GROUP or owner.bound_target is not None
        or (view == "groups" and owner.candidates())
    ):
        return "my_status", view
    return None


async def _status(
    owner: PersonalTools, ctx: PrivateToolContext, view: str
) -> dict[str, Any]:
    if view not in _GROUP:
        detail = (
            "progress" if view == "relationship" else view.removeprefix("affinity_")
        )
        data = await private_services.affinity_detail(
            ctx, {"view": detail}, private_only=True
        )
        if view == "relationship":
            return {
                "overall": {k: data[k] for k in ("level", "next_level", "progress")}
            }
        return {"scope": "本人私聊，不含群内流水", **data}

    if view == "groups":
        return {"groups": await owner.visible_groups(ctx.session)}
    group = await owner.group(ctx.session)
    scoped = replace(ctx, groups=[group], superuser_groups=[])
    if view == "board":
        result = await private_services.checkin_board(
            scoped, {"group": group.name}, self_only=True
        )
    else:
        result = await _checkin_status(scoped, None)
        result["relationship"] = await private_services.affinity_detail(
            scoped, {"view": "progress"}, private_only=True
        )
    ctx.session.expire_all()
    if await owner.group(ctx.session) != group:
        raise ToolError("当前绑定群授权已变化。", code=ERROR_PERMISSION)
    return result


async def read_explicit(
    owner: PersonalTools, ctx: PrivateToolContext, name: str, args: dict[str, Any]
) -> dict[str, Any]:
    field = "action" if name == "affinity" else "view"
    view = args.get(field)

    async def allowed() -> bool:
        return (
            args.keys() == {field}
            and requested_view(owner) == (name, view)
            and ctx.bot_id == owner.key.bot_id
            and ctx.user_id == owner.key.actor.storage_user_id
            and await owner.current_actor(ctx.session)
            and await check_feature_permission(
                ctx.user_id, None, "checkin", ctx.session
            )
        )

    if not isinstance(view, str) or not await allowed():
        raise ToolError("仅查询本人原话指定的好感或签到信息。", code=ERROR_PERMISSION)
    if name == "affinity":
        with affinity_store.user_files(ctx.user_id, owner.key.actor.user):
            result = await overview_payload(
                ctx.session, ctx.user_id, view, now=ctx.now, personal_read_only=True
            )
    else:
        result = await _status(owner, ctx, view)
    ctx.session.expire_all()
    if not await allowed():
        raise ToolError("本人好感查询授权已变化。", code=ERROR_PERMISSION)
    return result
