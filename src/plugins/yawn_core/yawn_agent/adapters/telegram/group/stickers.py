# ruff: noqa: TID252
"""Reuse QQ sticker policy and local catalog delivery in an exact Telegram room."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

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
from src.plugins.yawn_core.yawn_agent.stickers.reactions import search_reactions
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_PERMISSION,
    ERROR_UPSTREAM,
    ToolError,
)
from src.plugins.yawn_core.yawn_agent.tools.execution import ToolHandlerResult

from ..private.auto_sticker import _scope_state
from ..private.sticker_send import load_telegram_sticker_media
from .member import current_group_member

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolExecutionContext,
    )

STICKERS = "TELEGRAM_GROUP_AGENT_STICKERS"
_EXPLICIT = re.compile(r"(?:/表情|发(?:个|一张)?表情(?:包)?)[ \t:：]+([^\r\n]{1,24})")


def _root(bot_id: int, room_id: int) -> Path:
    return (
        sticker_library.agent_files_root()
        / "telegram"
        / "group_stickers"
        / str(bot_id)
        / str(room_id)
    )


def _catalog(root: Path) -> list[sticker_library.Sticker]:
    return [
        replace(
            item,
            aliases=tuple(tag for tag in item.aliases if _safe_search_label(tag, item)),
            tags=tuple(tag for tag in item.tags if _safe_search_label(tag, item)),
            description="",
            extra={},
        )
        for item in sticker_library.read_scoped_private_stickers(root)
        if (
            (item.source == "manual" and not item.origin)
            or (item.source == "member"
                and sticker_library.group_collection_origin(item.origin))
        )
        and item.added_by is None
        and _safe_search_label(item.name, item)
    ]


def _state_path(root: Path) -> Path | None:
    path = root / "delivery-state"
    try:
        if root.resolve(strict=True) != root:
            return None
    except (OSError, RuntimeError):
        return None
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        return None
    for name in ("usage", "stats", "history"):
        if any((path / f"{name}{suffix}").is_symlink() for suffix in (".json", ".tmp")):
            return None
    return path


def note_group_sticker_plain(bot_id: int, room_id: int, group_id: int) -> None:
    """Advance QQ's text spacing counter after a verified Telegram text receipt."""
    if os.getenv(STICKERS) != "1":
        return
    if (path := _state_path(_root(bot_id, room_id))) is not None:
        state, _ = _scope_state(path)
        state.note_plain(group_id)


def _closed() -> ToolError:
    return ToolError("本群目前不能发送这个表情", code=ERROR_PERMISSION)


def _reaction_schema(sticker_id: str) -> dict[str, Any]:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": 1,
        "description": "只发送本条成员请求中指定的、已批准表情，不接收 URL 或文件。",
        "items": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["reaction"]},
                "reaction_id": {"type": "string", "enum": [sticker_id]},
            },
            "required": ["type", "reaction_id"],
            "additionalProperties": False,
        },
    }


async def _send_binding(  # noqa: C901, PLR0913, PLR0915 - one scoped delivery closure
    *,
    bot: Bot,
    room: int,
    actor: int,
    group: int,
    root: Path,
    request: str,
    allowed: Callable[[], Awaitable[bool]],
    require_context: Callable[[ToolExecutionContext], None],
) -> NativeToolBinding | None:
    match = _EXPLICIT.fullmatch(request.strip())
    if match is None:
        return None

    from src.plugins.yawn_core.yawn_agent.tools.execution import NativeToolBinding
    from src.yawn_telegram_adapter import Adapter

    adapter = bot.adapter
    if not isinstance(adapter, Adapter):
        return None

    mode, matches = sticker_library.match_stickers(
        match[1], group, stickers=await asyncio.to_thread(_catalog, root)
    )
    if mode not in {"name", "id", "alias"} or len(matches) != 1:
        return None
    chosen = matches[0]
    path = _state_path(root)
    if path is None:
        return None

    state, lock = _scope_state(path)
    attempted = False

    async def available() -> bool:
        if attempted or not await allowed() or _state_path(root) != path:
            return False
        rows = await asyncio.to_thread(_catalog, root)
        policy = sticker_policy.exposure(group, inventory=rows, state=state)
        return policy.open and chosen in sticker_policy.sendable_now(
            group, rows, policy.settings, state=state
        )

    async def execute(
        args: dict[str, Any], context: ToolExecutionContext
    ) -> ToolHandlerResult:
        nonlocal attempted
        require_context(context)
        expected = {
            "segments": [{"type": "reaction", "reaction_id": chosen.sticker_id}]
        }
        if args != expected:
            raise _closed()
        async with lock:
            if not await available():
                raise _closed()
            settings = sticker_policy.effective_settings(group)
            try:
                media = await asyncio.to_thread(
                    load_telegram_sticker_media, root, chosen, settings.max_bytes
                )
            except sticker_library.StickerError:
                raise _closed() from None
            if (
                chosen.sha256
                and hashlib.sha256(media.data).hexdigest() != chosen.sha256
            ):
                raise _closed()

            async def before_attempt() -> bool:
                try:
                    member = await current_group_member(bot, room, actor)
                except (TelegramAdapterException, TimeoutError):
                    return False
                current = sticker_policy.effective_settings(group)
                return (
                    member is not None
                    and len(media.data) <= current.max_bytes
                    and await available()
                )

            try:
                receipt = await adapter.send_guarded_group_agent_sticker(
                    bot,
                    chat_id=room,
                    name=media.name,
                    data=media.data,
                    before_attempt=before_attempt,
                )
            except TelegramOutboundAuthorizationError:
                raise _closed() from None
            except TelegramAdapterException:
                receipt = None
            finally:
                attempted = True  # An uncertain upload must not be sent again.
            if receipt is None:
                msg = "Telegram 未确认表情送达，没有自动重发。"
                raise ToolError(msg, code=ERROR_UPSTREAM)
            await asyncio.to_thread(state.note_sent, group, [chosen.sticker_id])
            return ToolHandlerResult(
                {"message_id": receipt, "reaction_id": chosen.sticker_id},
                ends_turn=True,
            )

    if not await available():
        return None
    return NativeToolBinding(
        available=available,
        execute=execute,
        actions=frozenset({"send_group_msg"}),
        fields=frozenset({"segments"}),
        property_overrides={"segments": _reaction_schema(chosen.sticker_id)},
    )


async def group_sticker_bindings(  # noqa: PLR0913
    *,
    bot: Bot,
    room: int,
    actor: int,
    group: int,
    request: str | None,
    allowed: Callable[[], Awaitable[bool]],
    require_context: Callable[[ToolExecutionContext], None],
) -> dict[str, NativeToolBinding]:
    """Reuse originally registered search/send tools, not another sticker engine."""
    from src.plugins.yawn_core.yawn_agent.tools.execution import NativeToolBinding

    root = _root(int(bot.self_id), room)

    async def grant() -> bool:
        if os.getenv(STICKERS) != "1" or not await allowed():
            return False
        settings = sticker_policy.effective_settings(group)
        return settings.enabled and settings.group_open(group)

    async def sticker_open() -> bool:
        return await grant() and bool(await asyncio.to_thread(_catalog, root))

    async def search(
        args: dict[str, Any], context: ToolExecutionContext
    ) -> ToolHandlerResult:
        require_context(context)
        if not await grant():
            raise _closed()
        return ToolHandlerResult(
            search_reactions(
                str(args.get("query") or ""),
                limit=int(args.get("limit") or 5),
                inventory=await asyncio.to_thread(_catalog, root),
            )
        )

    if not await sticker_open():
        return {}
    bindings = {
        "search_reactions": NativeToolBinding(available=sticker_open, execute=search)
    }
    if (
        request
        and (
            send := await _send_binding(
                bot=bot,
                room=room,
                actor=actor,
                group=group,
                root=root,
                request=request,
                allowed=grant,
                require_context=require_context,
            )
        )
        is not None
    ):
        bindings["send_message"] = send
    return bindings
