"""One literal private sticker send through the existing QQ tool dispatcher."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.yawn_agent.private.delivery import OutItem
from src.plugins.yawn_core.yawn_agent.private.tools import (
    TOOLS_BY_NAME,
    ScopedPrivateLeaf,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_PERMISSION, ToolError

from .auto_sticker import TelegramAutoSticker
from .sticker_choices import explicit_vision, private_sticker_request

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from src.plugins.yawn_core.yawn_agent.private.tools import PrivateToolContext

    from .history import TelegramTextHistoryKey
    from .sticker_choices import TelegramStickerChoices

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


_ACTIONS = {
    "查看我的表情": "mine",
    "我的表情列表": "mine",
    "我的表情统计": "stats",
    "开启我的表情保护": "protect",
    "关闭我的表情保护": "unprotect",
}
_CHANGE = re.compile(
    r"(收藏|删除|重命名)我的表情[：:]\s*([^|：:\r\n]{1,16})(?:\s*\|\s*([^|：:\r\n]{1,16}))?"
)


def sticker_owner_request(text: str) -> dict[str, str] | None:
    """Bind a single action, including the literal label, to a direct instruction."""
    from src.plugins.yawn_core.yawn_agent.memory.hygiene import (
        contains_pii,
        looks_like_instruction,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.library import clean_name

    if action := _ACTIONS.get(text.strip()):
        return {"action": action}
    match = _CHANGE.fullmatch(text.strip())
    if match is None or (match[1] == "重命名") != bool(match[3]):
        return None
    labels = [value.strip() for value in (match[2], match[3]) if value]
    if any(
        not name
        or not name.isprintable()
        or clean_name(name) != name
        or contains_pii(name)
        or looks_like_instruction(name)
        for name in labels
    ):
        return None
    args = {
        "action": {"收藏": "steal", "删除": "remove", "重命名": "rename"}[match[1]],
        "name": labels[0],
    }
    if match[3]:
        args["new_name"] = labels[1]
    return args


async def private_sticker_owner_leaf(  # noqa: C901, PLR0913 - exact command + guarded tool dispatch
    bot: Bot,
    event: PrivateMessageEvent,
    scope: TelegramTextHistoryKey,
    expected: dict[str, Any],
    allowed: Callable[[], Awaitable[bool]],
    *,
    choices: TelegramStickerChoices,
) -> tuple[ScopedPrivateLeaf, ...]:
    from src.plugins.yawn_core.platform.message import AttachmentKind
    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.private.sticker_tool import (
        PROPERTIES,
        _safe_search_label,
        manage_stickers,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.library import (
        ScopedStickerOwner,
        StickerError,
        scoped_collection_protected,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.policy import (
        load_settings,
        steal_key,
    )

    from .attachment_export import _original
    from .auto_sticker import _scope_state, _state_path
    from .sticker_intake import (
        COLLECTED_NOTICE,
        collect_telegram_private_sticker,
    )
    from .sticker_send import telegram_private_sticker_root

    root = telegram_private_sticker_root(scope)
    if (
        root is None
        or not _original(event)
        or getattr(event, "edit_date", None) is not None
        or str(event.from_.id) != scope.actor.user.platform_id
        or event.chat.id != event.from_.id
        or str(scope.bot_id) != bot.self_id
        or (incoming := incoming_from_telegram(event)) is None
        or incoming.forwarded
        or private_sticker_request(incoming.text) != expected
        or not await allowed()
        or (path := _state_path(root)) is None
    ):
        return ()
    action = expected["action"]
    vision = explicit_vision(incoming.text)
    index = expected.get("index")
    selected = choices.pick(scope, event, index) if index is not None else None
    view = replace(
        TOOLS_BY_NAME["stickers"],
        description="仅按本人本轮原文操作本私聊表情库。收藏只取本人引用或明确指定序号的一张本人原图；未明示识图就不识图，仍需审核。不发送图片。",
        properties={
            key: {**PROPERTIES[key], "enum": [value]} for key, value in expected.items()
        },
        required=tuple(expected),
        writes=action not in {"mine", "stats"},
    )
    state, lock = _scope_state(path)
    attempted = False

    async def run(args: dict[str, Any], ctx: PrivateToolContext) -> dict[str, Any]:  # noqa: C901
        nonlocal attempted
        denied = ToolError(
            "只能按本人本轮明确指定的操作管理私聊表情。", code=ERROR_PERMISSION
        )
        async with lock:
            if (
                attempted
                or args != expected
                or ctx.bot_id != scope.bot_id
                or ctx.user_id != scope.actor.storage_user_id
                or not await allowed()
                or _state_path(root) != path
            ):
                raise denied
            attempted = True
            if action == "steal":
                if scoped_collection_protected(root):
                    return {
                        "action": action,
                        "done": False,
                        "note": "你已开启本私聊表情保护，未下载或收藏。",
                    }
                key = steal_key(None, ctx.user_id)
                initial_settings = load_settings()

                async def can_collect() -> bool:
                    settings = load_settings()
                    return (
                        settings == initial_settings
                        and settings.private_steal_enabled
                        and settings.steal_mode != "off"
                        and settings.enabled
                        and settings.private_enabled
                        and settings.collect_mode != "off"
                        and ctx.user_id not in settings.steal_protected_users
                        and (not vision or settings.ai_label_enabled)
                        and (
                            settings.steal_photos
                            or (
                                selected is not None
                                and selected.kind is AttachmentKind.STICKER
                            )
                            or (
                                index is None
                                and getattr(event.reply_to_message, "sticker", None)
                                is not None
                            )
                        )
                        and (
                            index is None
                            or choices.pick(scope, event, index) is selected
                        )
                        and _state_path(root) == path
                        and not scoped_collection_protected(root)
                        and state.steals_today(key) < settings.private_daily_steals
                        and not state.steal_cooldown(
                            key, settings.steal_cooldown_seconds
                        )
                        and await allowed()
                    )

                notice = await collect_telegram_private_sticker(
                    bot,
                    event,
                    scope,
                    before_attempt=can_collect,
                    choices=choices,
                )
                if notice is None:
                    raise denied
                created = notice.startswith(COLLECTED_NOTICE)
                if created:
                    state.note_steal(key)
                return {"action": action, "done": created, "note": notice}

            try:
                catalog = await asyncio.to_thread(ScopedStickerOwner.read, root)
                catalog = replace(
                    catalog,
                    collected=tuple(
                        item
                        for item in catalog.collected
                        if _safe_search_label(item.name, item)
                    ),
                    available=tuple(
                        item
                        for item in catalog.available
                        if _safe_search_label(item.name, item)
                    ),
                )
                if not await allowed() or _state_path(root) != path:
                    raise denied
                outcome = manage_stickers(
                    args, ctx, scope=catalog, scoped_stats=state.stats()
                )
                if action == "protect":
                    choices.clear_scope(scope.bot_id, scope.actor.user)
                if not await allowed():
                    raise denied
            except (StickerError, OSError, ValueError, RuntimeError) as exc:
                raise denied from exc
            return outcome

    return (ScopedPrivateLeaf(view, run),)
