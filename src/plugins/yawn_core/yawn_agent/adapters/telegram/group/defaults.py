"""Reversible Telegram default speaking permissions for QQ's whole_mute action."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from nonebot.adapters.telegram.model import ChatPermissions

from src.plugins.yawn_core.yawn_agent.group import group_manage

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot


_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
_CHANGED = "本群默认权限或禁言记录已变化，未覆盖其他管理员的设置。"
_NO_RECORD = "只可解除本 Bot 在本群已确认、且默认权限未变的全员禁言。"
_SPEAK = frozenset(
    name for name in ChatPermissions.model_fields
    if name.startswith("can_send_") or name == "can_add_web_page_previews"
)


@dataclass(frozen=True, slots=True)
class Defaults:
    before: frozenset[str]
    after: frozenset[str]
    enable: bool


async def plan(bot: Bot, chat: int, group: int, *, enable: bool) -> Defaults:
    """Read defaults live; never infer a permissive 'unmute everyone' set."""
    info = await bot.get_chat(chat_id=chat)
    if info.id != chat or info.type != "supergroup" or info.permissions is None:
        raise group_manage.ManageError("无法核对当前超级群默认权限。")
    now = frozenset(
        key for key in ChatPermissions.model_fields
        if getattr(info.permissions, key) is True
    )
    saved = group_manage.load(group, strict=True).get("telegram_whole_mute")
    if enable:
        if saved or not now & _SPEAK:
            raise group_manage.ManageError("已有禁言或权限记录，不会重复覆盖。")
        return Defaults(now, now - _SPEAK, enable=True)
    if not (
        isinstance(saved, dict)
        and saved.get("bot") == bot.self_id
        and saved.get("chat") == chat
        and isinstance(original := saved.get("original"), list)
        and all(
            isinstance(key, str) and key in ChatPermissions.model_fields
            for key in original
        )
        and saved.get("confirmed") is True
    ):
        raise group_manage.ManageError(_NO_RECORD)
    restored = frozenset(original)
    if not restored & _SPEAK or restored - _SPEAK != now:
        raise group_manage.ManageError(_CHANGED)
    return Defaults(now, restored, enable=False)


async def apply(
    bot: Bot, chat: int, group: int, expected: Defaults,
    allowed: Callable[[], Awaitable[bool]],
) -> None:
    async with _locks.setdefault(group, asyncio.Lock()):
        if not await allowed():
            raise group_manage.ManageError("本群授权或管理权限已变化。")
        if await plan(bot, chat, group, enable=expected.enable) != expected:
            raise group_manage.ManageError(_CHANGED)
        permissions = ChatPermissions.model_validate(
            {name: name in expected.after for name in ChatPermissions.model_fields}
        )
        # Save the recovery snapshot BEFORE muting. On an ambiguous API failure,
        # retain the evidence but never turn it into an automatic right to restore.
        key = "telegram_whole_mute"
        if expected.enable:
            snapshot = {
                "bot": bot.self_id, "chat": chat,
                "original": sorted(expected.before), "confirmed": False,
            }
            group_manage.update(group, lambda data: data.update({key: snapshot}))
        if not await bot.set_chat_permissions(
            chat_id=chat, permissions=permissions,
            use_independent_chat_permissions=True,
        ):
            msg = "Telegram 未确认修改默认权限，请由管理员核对。"
            raise group_manage.ManageError(msg)
        if expected.enable:
            group_manage.update(group, lambda data: data[key].update(confirmed=True))
        else:
            group_manage.update(group, lambda data: data.pop(key, None))
