"""Existing QQ sticker menu and rotation bound to one Telegram private catalog."""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.plugins.yawn_core.yawn_agent.private.delivery import NativeArtifactReceipt
from src.plugins.yawn_core.yawn_agent.stickers.library import (
    StickerError,
    match_stickers,
    read_scoped_private_stickers,
    scoped_sticker_intake_ready,
)
from src.plugins.yawn_core.yawn_agent.stickers.markup import sticker_instruction
from src.plugins.yawn_core.yawn_agent.stickers.policy import (
    _Store,
    load_settings,
    menu_entries,
    pick_sticker,
)

from .media_delivery import deliver_telegram_private_media
from .sticker_send import (
    _sticker_enabled,
    load_telegram_sticker_media,
    telegram_private_sticker_root,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import PrivateMessageEvent

    from src.plugins.yawn_core.yawn_agent.private.delivery import OutItem
    from src.plugins.yawn_core.yawn_agent.stickers.library import Sticker
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings

    from .history import TelegramTextHistoryKey


@lru_cache(maxsize=128)
def _scope_state(path: Path) -> tuple[_Store, asyncio.Lock]:
    return _Store(path), asyncio.Lock()


def _state_path(root: Path) -> Path | None:
    path = root / "delivery-state"
    if not scoped_sticker_intake_ready(root) or path.is_symlink():
        return None
    if path.exists() and not path.is_dir():
        return None
    for stem in ("usage", "stats", "history"):
        if any((path / f"{stem}{ext}").is_symlink() for ext in (".json", ".tmp")):
            return None
    return path


def _has_budget(state: _Store, settings: StickerSettings) -> bool:
    return (
        _sticker_enabled(settings)
        and settings.max_per_message > 0
        and state.usage()["totals"]["private_sent"] < settings.private_daily_limit
        and not state.cooldown_remaining(0, settings.private_cooldown_seconds)
    )


class TelegramAutoSticker:
    """Offer only approved names from the exact native Bot/user/storage scope."""

    def __init__(self, scope: TelegramTextHistoryKey) -> None:
        self.root = telegram_private_sticker_root(scope)
        self.offered: frozenset[str] = frozenset()
        self.attempted = False
        self.explicit: Sticker | None = None

    def menu(self) -> str:
        if self.root is None or (path := _state_path(self.root)) is None:
            return ""
        settings = load_settings()
        state, _ = _scope_state(path)
        if not _has_budget(state, settings):
            return ""
        menu = menu_entries(
            0,
            read_scoped_private_stickers(self.root),
            size=settings.menu_size,
            settings=settings,
            state=state,
        )
        self.offered = frozenset(name for name, _ in menu)
        return (
            sticker_instruction(
                menu, (), frequency=settings.frequency, max_per_message=1
            )
            if menu
            else ""
        )

    def offer_explicit(self, query: str) -> bool:
        """Pin exactly one approved name or alias, not an ID, tag or path."""
        from src.plugins.yawn_core.yawn_agent.private.sticker_tool import (
            _safe_search_label,
        )

        root = self.root
        if (
            root is None
            or not _sticker_enabled(load_settings())
            or _state_path(root) is None
        ):
            return False
        mode, matches = match_stickers(
            query, None, stickers=read_scoped_private_stickers(root)
        )
        if mode not in {"name", "alias"} or len(matches) != 1:
            return False
        (item,) = matches
        if (
            item.origin.get("via") == "group"
            or item.origin.get("group_id") is not None
            or not _safe_search_label(item.name, item)
            or not _safe_search_label(query, item)
        ):
            return False
        self.explicit = item
        self.offered = frozenset({query})
        return True

    async def send(  # noqa: C901, PLR0911 - result maps to the shared native delivery receipt
        self,
        bot: Bot,
        event: PrivateMessageEvent,
        item: OutItem,
        before_attempt: Callable[[], Awaitable[bool]],
    ) -> NativeArtifactReceipt:
        skipped = NativeArtifactReceipt("not_sent")
        root = self.root
        if self.attempted or item.value not in self.offered or root is None:
            return skipped
        self.attempted = True
        if (path := _state_path(root)) is None:
            return skipped
        state, lock = _scope_state(path)
        async with lock:
            if not await before_attempt():
                return NativeArtifactReceipt("authorization_lost")
            settings = load_settings()
            if not _has_budget(state, settings):
                return skipped
            rows = await asyncio.to_thread(read_scoped_private_stickers, root)
            _, matches = match_stickers(item.value, None, stickers=rows)
            if self.explicit is not None:
                matches = [item for item in matches if item == self.explicit]
            chosen = pick_sticker(
                0,
                matches,
                settings=settings,
                strict=True,
                state=state,
            )
            if chosen is None:
                return skipped
            try:
                media = await asyncio.to_thread(
                    load_telegram_sticker_media, root, chosen, settings.max_bytes
                )
            except StickerError:
                return skipped

            async def guard() -> bool:
                current = load_settings()
                return (
                    await before_attempt()
                    and _has_budget(state, current)
                    and len(media.data) <= current.max_bytes
                    and chosen
                    in await asyncio.to_thread(read_scoped_private_stickers, root)
                )

            try:
                ids = await deliver_telegram_private_media(
                    bot, event, (media,), before_attempt=guard
                )
            except TelegramOutboundAuthorizationError:
                return NativeArtifactReceipt("authorization_lost")
            except TelegramRateLimitError:
                return NativeArtifactReceipt("unknown")
            if not ids:
                return NativeArtifactReceipt("unknown")
            await asyncio.to_thread(
                state.note_sent, 0, [chosen.sticker_id], private=True
            )
            return NativeArtifactReceipt("confirmed", ids[0])
