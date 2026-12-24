# ruff: noqa: TID252
"""Same-person Telegram shared notes: explicit, revocable and scoped to one group."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ...memory import link as memory_link
from .private.agent_identity import TelegramPrivateAgentIdentity
from .private.history import TelegramTextHistoryKey
from .private.pilot_bootstrap import _MEMORY_ROOT, _configured_private_root
from .private.profile import (
    TelegramPrivateRecord,
    _update_scoped_record,
    private_note_content,
    read_telegram_private_record,
)

if TYPE_CHECKING:
    from ...group.agent_bridge import RelayScope


def shareable_note(note: object) -> str | None:
    """Reuse the original memory link policy and the private Agent's content filter."""
    if not memory_link.share_enabled():
        return None
    safe = private_note_content(note)
    return memory_link._clean_shared(safe) if safe else None


def _key(scope: RelayScope) -> TelegramTextHistoryKey:
    return TelegramTextHistoryKey(
        int(scope.bot_id), TelegramPrivateAgentIdentity(scope.actor, scope.user_id)
    )


def read_shared_note(scope: RelayScope) -> str | None:
    root = _configured_private_root(os.environ, _MEMORY_ROOT)
    if root is None or not memory_link.share_enabled():
        return None
    data = read_telegram_private_record(
        root, _key(scope), TelegramPrivateRecord.SHARED_NOTE
    )
    if not data or (data.get("group"), data.get("mapped_group")) != (
        scope.group.platform_id,
        scope.group_id,
    ):
        return None
    return shareable_note(data.get("note"))


def revoke_for_owner(bot_id: int, actor: TelegramPrivateAgentIdentity) -> bool:
    """Revoke even when the owner can no longer moderate the previous group."""
    root = _configured_private_root(os.environ, _MEMORY_ROOT)
    if root is None:
        return False
    try:
        return _update_scoped_record(
            root,
            TelegramTextHistoryKey(bot_id, actor),
            TelegramPrivateRecord.SHARED_NOTE,
            {},
            lambda _: ({}, True),
        )
    except (OSError, ValueError, RuntimeError):
        return False


def write_shared_note(scope: RelayScope, note: str | None) -> bool:
    """Replace or revoke the published fact; never read a private fact."""
    root = _configured_private_root(os.environ, _MEMORY_ROOT)
    safe = shareable_note(note) if note is not None else None
    if root is None or (note is not None and safe is None):
        return False
    try:
        return _update_scoped_record(
            root,
            _key(scope),
            TelegramPrivateRecord.SHARED_NOTE,
            {},
            lambda _: (
                {
                    "group": scope.group.platform_id,
                    "mapped_group": scope.group_id,
                    "note": safe,
                }
                if safe is not None
                else {},
                True,
            ),
        )
    except (OSError, ValueError, RuntimeError):
        return False
