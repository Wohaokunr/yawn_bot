# ruff: noqa: TID252, E501, TRY003, PLR2004
"""私聊工具 ``stickers``：私聊里也能“偷”他发来的表情包、查表情包库、看他贡献过哪些。

- ``steal``：把他本轮（或 10 分钟内）发来的一张图存进表情包库。可以是他让你收藏，
  也可以是你自己喜欢就偷——两种都走这一个动作；名字/标签不写就让识图模型起；
- ``search``：按名字/情绪/图上的字在私聊能用的（所有群可用的）表情包里找，返回名字，
  正文写 ``[表情:名字]`` 就能发；
- ``mine``：他收藏/被偷过的表情包（名字、状态、发过几次），以及他在不在“别偷我的图”名单里；
- ``rename`` / ``remove``：改他自己收藏的那张的名字、把他名下的某一张从库里拿掉；
- ``protect`` / ``unprotect``：以后别偷（存）他发的图 / 取消；
- ``stats``：表情包库概况（多少张能用、最近常发哪些、他贡献了几张）。

后四类和群聊 ``my_stickers`` 共用 ``sticker_self_service``，只作用于他本人。

闸门：表情包总开关、``private_steal_enabled``、``steal_mode``、每人每日 ``private_daily_steals``、
冷却；默认只收 QQ 标成表情包的图（``steal_photos`` 打开才收照片），私聊来的照片一律待审核；
他在“别偷我的图”名单里时不偷。偷来的图对所有群开放与否由管理员在 WebUI 决定（默认全部可用）。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from ..memory.hygiene import contains_pii, looks_like_instruction
from ..stickers.intake import check_image_shape, intake_image
from ..stickers.library import (
    STATUS_ACTIVE,
    STATUS_PENDING,
    StickerError,
    all_stickers,
    available_stickers,
    is_available,
    looks_like_placeholder,
    read_scoped_private_stickers,
    search_text,
)
from ..stickers.policy import (
    load_settings,
    note_steal,
    stats_snapshot,
    steal_cooldown_remaining,
    steal_key,
    steals_today,
)
from ..tools.args import (
    ERROR_INVALID_ARGS,
    ERROR_NOT_FOUND,
    ERROR_PERMISSION,
    ERROR_QUOTA,
    ERROR_UPSTREAM,
    ToolError,
    validate_tool_arguments,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping
    from pathlib import Path

    from ..adapters.telegram.private.history import TelegramTextHistoryKey
    from ..stickers.library import ScopedStickerOwner, Sticker
    from .tools import PrivateToolContext

ACTIONS = ("steal", "search", "mine", "rename", "remove", "protect", "unprotect", "stats")
RECENT_SECONDS = 10 * 60
RECENT_PER_USER = 4
SEARCH_LIMIT = 8
DESCRIPTION = (
    "表情包：steal 把他发来的一张图存进你的表情包库（他让你收藏，或者你自己喜欢就偷，都用它；"
    "默认取他这条消息里的图，没有就取 10 分钟内他发的最近一张，index 指定第几张；name/tags 不写就让识图模型看图起）；"
    "search 按名字/别名/情绪/图上的字找能发的表情包（query），正文写 [表情:名字] 发；mine 看他收藏/被你偷过的表情包；"
    "rename 给他自己收藏的那张改名（name → new_name）；remove 把他名下的某一张从库里拿掉（name）；"
    "protect 以后不存他发的图，unprotect 取消；stats 看表情包库概况。"
    "没有本轮成功的 steal 不能说“偷到了/收藏好了”，没有成功的 remove/rename/protect 不能说“删掉了/改好了/不存了”"
)
PROPERTIES: dict[str, Any] = {
    "action": {"type": "string", "enum": list(ACTIONS)},
    "index": {"type": "integer", "minimum": 1, "maximum": 4, "description": "第几张图（从 1 数，默认 1）"},
    "name": {"type": "string", "minLength": 1, "maxLength": 16},
    "tags": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 10}, "maxItems": 6},
    "description": {"type": "string", "maxLength": 120},
    "query": {"type": "string", "minLength": 1, "maxLength": 20},
    "new_name": {"type": "string", "minLength": 1, "maxLength": 16, "description": "rename 时的新名字"},
}

PRIVATE_SEARCH_PROPERTIES = {
    "action": {**PROPERTIES["action"], "enum": ["search"]},
    "query": PROPERTIES["query"],
}

_EXPLICIT_PRIVATE_SEARCH = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:(?:搜索|查找|查|找)\s*(?:我的|我收藏的|本私聊的)"
    r"(?:已批准的)?表情(?:包库|包|库)?|在(?:我的|本私聊的)表情(?:包库|包|库)?里(?:搜索|查找|找))"
    r"(?:\s*[:：]\s*| +)(?P<query>.+)"
)
_Scope = TypeVar("_Scope")


class RecentStickerImages(Generic[_Scope]):
    """One bounded window per transport. References only, never downloaded bytes."""

    def __init__(self) -> None:
        self.rows: dict[_Scope, list[tuple[float, dict[str, Any]]]] = {}

    def remember(self, key: _Scope, media: list[dict[str, Any]] | None, *, now: float | None = None) -> None:
        images = [dict(item) for item in media or [] if str(item.get("type") or "") == "image"]
        if not images:
            return
        now = time.monotonic() if now is None else now
        rows = [row for row in self.rows.get(key, []) if now - row[0] < RECENT_SECONDS]
        rows.extend((now, item) for item in images)
        self.rows[key] = rows[-RECENT_PER_USER:]
        if len(self.rows) > 4096:
            self.rows.pop(next(iter(self.rows)))

    def recent(self, key: _Scope, *, now: float | None = None) -> list[dict[str, Any]]:
        now = time.monotonic() if now is None else now
        rows = [row for row in self.rows.get(key, []) if now - row[0] < RECENT_SECONDS]
        if rows:
            self.rows[key] = rows
        else:
            self.rows.pop(key, None)
        return [item for _ts, item in rows]


_recent = RecentStickerImages[int]()


def remember_media(user_id: int, media: list[dict[str, Any]] | None, *, now: float | None = None) -> None:
    """记住他最近发来的图片引用（进程内、有界、10 分钟），供之后几轮 steal 用。"""
    _recent.remember(user_id, media, now=now)


def recent_media(user_id: int, *, now: float | None = None) -> list[dict[str, Any]]:
    return _recent.recent(user_id, now=now)


def reset_for_tests() -> None:
    _recent.rows.clear()


def _is_qq_sticker(ref: dict[str, Any]) -> bool:
    sub_type = ref.get("sub_type", ref.get("subType"))
    return str(sub_type or "") == "1"


def _pick(ctx: PrivateToolContext, index: int) -> dict[str, Any]:
    current = [item for item in getattr(ctx, "media", []) or [] if str(item.get("type") or "") == "image"]
    return pick_sticker_image(current or list(reversed(recent_media(ctx.user_id))), index)


def pick_sticker_image(pool: list[dict[str, Any]], index: int) -> dict[str, Any]:
    """The same 1-based choice for an authorized pool in either transport."""
    if not pool:
        raise ToolError(
            "他这条消息和最近 10 分钟都没有发图片",
            code=ERROR_NOT_FOUND,
            hint="让他先把那张表情包发过来",
        )
    if not 1 <= index <= len(pool):
        raise ToolError(f"只有 {len(pool)} 张图", code=ERROR_INVALID_ARGS)
    return pool[index - 1]


async def _steal(args: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:  # noqa: C901, PLR0912
    settings = load_settings()
    if not settings.enabled or not settings.private_steal_enabled or settings.steal_mode == "off":
        raise ToolError("表情包收藏/偷图在私聊里没开", code=ERROR_PERMISSION, hint="如实说现在存不了，别说存好了")
    if ctx.user_id in settings.steal_protected_users:
        raise ToolError("他说过别存他的图", code=ERROR_PERMISSION, hint="尊重他的意思")
    key = steal_key(None, ctx.user_id)
    if not ctx.is_superuser and steals_today(key) >= settings.private_daily_steals:
        raise ToolError(f"今天已经存了 {settings.private_daily_steals} 张他发的图，明天再说", code=ERROR_QUOTA)
    wait = steal_cooldown_remaining(key)
    if wait > 0 and not ctx.is_superuser:
        raise ToolError(f"刚存过一张，还要等 {int(wait) + 1} 秒", code=ERROR_QUOTA)
    ref = _pick(ctx, int(args.get("index") or 1))
    qq_sticker = _is_qq_sticker(ref)
    if not qq_sticker and not settings.steal_photos:
        raise ToolError(
            "这张是普通照片/截图，不是表情包，不存",
            code=ERROR_PERMISSION,
            hint="只收 QQ 表情包；如实说明",
        )
    from ..sandbox.inbox import Attachment, InboxError, fetch_bytes

    attachment = Attachment(
        key="m1",
        media_type="image",
        source="current",
        ref={key_: value for key_, value in ref.items() if key_ != "type"},
        index=1,
        sender_id=ctx.user_id,
    )
    try:
        fetched = await fetch_bytes(ctx.bot, 0, attachment, max_bytes=settings.max_bytes)
    except InboxError as exc:
        raise ToolError("没取到这张图", code=ERROR_UPSTREAM, hint="图可能过期了，让他重新发一次；别说存好了") from exc
    try:
        check_image_shape(fetched.data, settings)
    except StickerError as exc:
        raise ToolError(str(exc), code=ERROR_PERMISSION, hint="如实说这张存不了") from exc
    # 私聊来的照片一律待审核；表情包看偷图模式（超级管理员发的直接可用）。
    auto = settings.steal_mode == "auto" and qq_sticker
    status = STATUS_ACTIVE if auto or ctx.is_superuser else STATUS_PENDING
    origin: dict[str, Any] = {"via": "private", "sender_id": ctx.user_id, "qq_sticker": qq_sticker}
    if ctx.nickname:
        origin["sender_name"] = str(ctx.nickname)[:24]
    try:
        result = await intake_image(
            fetched.data,
            name=str(args.get("name") or ""),
            tags=args.get("tags") or [],
            description=str(args.get("description") or ""),
            source="stolen",
            status=status,
            added_by=ctx.user_id,
            origin=origin,
            settings=settings,
        )
    except StickerError as exc:
        raise ToolError(
            str(exc),
            code=ERROR_PERMISSION if exc.reason in {"trashed", "blocked"} else ERROR_INVALID_ARGS,
            hint="自己看图起个名字，name 再调用一次" if exc.reason == "no_name" else "别说存好了",
        ) from exc
    if result.created:
        note_steal(key)
    sticker = result.sticker
    payload: dict[str, Any] = {
        "action": "steal",
        "done": result.created,
        "already_in_library": not result.created,
        "name": sticker.name,
        "tags": list(sticker.tags),
    }
    if is_available(sticker, None):
        payload["status"] = "可用"
        payload["next"] = f"私聊和群里都能写 [表情:{sticker.name}] 发它"
    elif sticker.usable:
        payload["status"] = "只在部分群可用"
    else:
        payload["status"] = "待管理员审核"
        payload["next"] = "告诉他交给管理员审核了，通过后才能用；别说已经能用了"
    if result.named_by == "ai":
        payload["named_by"] = "识图模型看图起的名字"
    if result.held_for_review:
        payload["note"] = "识图模型觉得这张不太适合当表情包，先给管理员看看"
    return payload


def _search(
    args: dict[str, Any], *, candidates: Iterable[Sticker] | None = None
) -> dict[str, Any]:
    query = str(args.get("query") or "").strip().casefold()
    if not query:
        raise ToolError("search 要写 query", code=ERROR_INVALID_ARGS)
    # 名字/别名正好对上的排前面，其次标签，再其次说明和图上的字；同名只留一条。
    scored: list[tuple[int, int, str, tuple[str, ...]]] = []
    seen: set[str] = set()
    source = available_stickers(None) if candidates is None else candidates
    for position, item in enumerate(source):
        key = "".join(item.name.split()).casefold()
        if key in seen or query not in search_text(item).casefold():
            continue
        seen.add(key)
        names = [item.name.casefold(), *(alias.casefold() for alias in item.aliases)]
        rank = 0 if query in names else 1 if any(query in name for name in names) else 2 if any(query in tag.casefold() for tag in item.tags) else 3
        scored.append((rank, position, item.name, item.tags[:3]))
    scored.sort()
    rows = [{"name": name, "tags": list(tags)} for _rank, _position, name, tags in scored[:SEARCH_LIMIT]]
    if candidates is not None:
        hint = "仅查询已批准的名称与标签，未发送表情。" if rows else "本私聊没找到匹配的已批准表情。"
    else:
        hint = "正文写 [表情:名字] 发" if rows else "没找到；别编名字"
    return {"action": "search", "found": rows, "next": hint}


def _safe_search_label(label: str, item: Sticker) -> bool:
    return (
        label.isprintable()
        and not looks_like_placeholder(label, item.sticker_id)
        and label.casefold() != item.file_name.rsplit("/", 1)[-1].casefold()
        and "/" not in label
        and "\\" not in label
        and not contains_pii(label)
        and not looks_like_instruction(label)
    )


def _scoped_search(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    candidates = (
        replace(
            item,
            aliases=tuple(label for label in item.aliases if _safe_search_label(label, item)),
            tags=tuple(label for label in item.tags if _safe_search_label(label, item)),
            description="",
            extra={},
        )
        for item in read_scoped_private_stickers(root)
        if item.origin.get("via") != "group"
        and item.origin.get("group_id") is None
        and _safe_search_label(item.name, item)
    )
    return _search(args, candidates=candidates)


def explicit_private_sticker_query(text: str) -> str | None:
    """Bind the literal query from a direct request to search one's own library."""
    match = _EXPLICIT_PRIVATE_SEARCH.fullmatch(text.strip())
    query = match["query"].strip() if match is not None else ""
    limit = PRIVATE_SEARCH_PROPERTIES["query"]["maxLength"]
    return query if 0 < len(query) <= limit and query.isprintable() else None


def scoped_sticker_search_enabled() -> bool:
    from ..adapters.telegram.private.sticker_send import _sticker_enabled

    return _sticker_enabled(load_settings())


async def scoped_sticker_search(
    scope: TelegramTextHistoryKey,
    args: Mapping[str, object],
    *,
    current_scope: Callable[[], Awaitable[TelegramTextHistoryKey | None]],
) -> dict[str, Any]:
    """Find approved labels through the original private query; never send media.

    The caller supplies the currently authorized private scope, including the
    opt-in for using its catalog. Results contain no file or origin details.
    """
    from ..adapters.telegram.private.sticker_send import telegram_private_sticker_root

    supplied = validate_tool_arguments("stickers", PRIVATE_SEARCH_PROPERTIES, ("action", "query"), dict(args))

    async def require_scope() -> None:
        if await current_scope() != scope or not scoped_sticker_search_enabled():
            raise ToolError("当前私聊未获准查询表情包。", code=ERROR_PERMISSION)

    await require_scope()
    root = telegram_private_sticker_root(scope)
    if root is None:
        raise ToolError("当前私聊表情包不可用。", code=ERROR_PERMISSION)
    result = await asyncio.to_thread(_scoped_search, root, supplied)
    await require_scope()
    return result


def _mine(ctx: PrivateToolContext, *, scope: ScopedStickerOwner | None = None, scoped_stats: Mapping[str, Any] | None = None) -> dict[str, Any]:
    stats = (scoped_stats or {}) if scope is not None else stats_snapshot()
    rows = []
    for item in (scope.collected if scope is not None else all_stickers()):
        origin = item.origin
        if scope is not None or item.added_by == ctx.user_id or str(origin.get("sender_id") or "") == str(ctx.user_id):
            row = stats.get(item.sticker_id)
            rows.append(
                {
                    "name": item.name,
                    "status": "可用" if item.usable else ("待审核" if item.status == STATUS_PENDING else "停用"),
                    "stolen": item.source == "stolen",
                    "sent_times": int(row.get("uses", 0)) if isinstance(row, dict) else 0,
                }
            )
    return {
        "action": "mine",
        "count": len(rows),
        "stickers": rows[-20:],
        "protected": bool(scope and scope.protected) or ctx.user_id in load_settings().steal_protected_users,
    }


def _stats(ctx: PrivateToolContext, *, scope: ScopedStickerOwner | None = None, scoped_stats: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """库概况：只给数量和名字，不给来源、不给别人的信息。"""

    usable = list(scope.available) if scope is not None else available_stickers(None)
    stats = (scoped_stats or {}) if scope is not None else stats_snapshot()

    def uses(sticker_id: str) -> int:
        row = stats.get(sticker_id)
        return int(row.get("uses", 0)) if isinstance(row, dict) else 0

    top = sorted(usable, key=lambda item: -uses(item.sticker_id))[:5]
    mine = list(scope.collected) if scope is not None else [item for item in all_stickers() if item.added_by == ctx.user_id or str(item.origin.get("sender_id") or "") == str(ctx.user_id)]
    return {
        "action": "stats",
        "usable_here": len(usable),
        "most_sent": [item.name for item in top if uses(item.sticker_id) > 0],
        "from_him": len(mine),
        "newest": [item.name for item in usable[-3:]],
    }


async def stickers_tool(args: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:
    if ctx.tool_view is not None:
        if ctx.sticker_search_runner is None:
            raise ToolError("当前私聊不能查询表情库。", code=ERROR_PERMISSION)
        return await ctx.sticker_search_runner(args)

    action = str(args.get("action") or "")
    if action == "steal":
        return await _steal(args, ctx)
    if action == "search":
        return _search(args)
    return manage_stickers(args, ctx)


def manage_stickers(
    args: dict[str, Any], ctx: PrivateToolContext, *,
    scope: ScopedStickerOwner | None = None, scoped_stats: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    action = str(args.get("action") or "")
    if action == "mine":
        return _mine(ctx, scope=scope, scoped_stats=scoped_stats)
    if action == "stats":
        return _stats(ctx, scope=scope, scoped_stats=scoped_stats)
    from ..stickers import self_service as service

    if action == "rename":
        return {"action": action, "done": True, **service.rename_own(ctx.user_id, None, str(args.get("name") or ""), str(args.get("new_name") or ""), scope=scope)}
    if action == "remove":
        return {"action": action, "done": True, **service.remove_own(ctx.user_id, None, str(args.get("name") or ""), scope=scope)}
    if action in {"protect", "unprotect"}:
        return {"action": action, "done": True, **service.protect(ctx.user_id, on=action == "protect", scope=scope)}
    raise ToolError(f"不认识的动作 {action}", code=ERROR_INVALID_ARGS)


__all__ = [
    "ACTIONS",
    "DESCRIPTION",
    "PRIVATE_SEARCH_PROPERTIES",
    "PROPERTIES",
    "RecentStickerImages",
    "explicit_private_sticker_query",
    "manage_stickers",
    "pick_sticker_image",
    "recent_media",
    "remember_media",
    "reset_for_tests",
    "scoped_sticker_search",
    "scoped_sticker_search_enabled",
    "stickers_tool",
]
