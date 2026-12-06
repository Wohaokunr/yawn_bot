"""Read an explicitly provisioned Telegram private profile; no legacy fallback."""

from __future__ import annotations

import json
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    from .telegram_private_history import TelegramTextHistoryKey

_MAX_NATIVE_DIGITS = 16
_MAX_CANONICAL_ID = 2**63 - 1
_MAX_PROFILE_BYTES = 32_768


@dataclass(frozen=True, slots=True, repr=False)
class TelegramPrivateProfile:
    persona: dict[str, Any]
    preferences: dict[str, Any]


def _valid_native_id(value: str) -> bool:
    return (
        0 < len(value) <= _MAX_NATIVE_DIGITS
        and value.isascii()
        and value.isdecimal()
        and not value.startswith("0")
    )


def _profile_bytes(
    root: Path, bot_id: str, native_id: str, storage_id: int
) -> bytes | None:
    if root.resolve(strict=True) != root:
        return None
    directory = root
    for component in ("telegram", "private_profiles", bot_id, native_id):
        directory /= component
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return None
    path = directory / f"{storage_id}.json"
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_PROFILE_BYTES:
        return None
    with path.open("rb") as stream:
        raw = stream.read(_MAX_PROFILE_BYTES + 1)
    return raw if len(raw) <= _MAX_PROFILE_BYTES else None


def load_telegram_private_profile(
    root: Path, scope: TelegramTextHistoryKey
) -> TelegramPrivateProfile | None:
    """Read only the current active scope from a trusted service-owned root.

    The caller must authorize this scope first. Nothing reads the QQ profile
    store, and this helper does not write profiles or feed content to prompts.
    Directory names are internal; no paths or contents are logged on errors.
    """
    native_id = scope.actor.user.platform_id
    storage_id = scope.actor.storage_user_id
    if (
        not root.is_absolute()
        or not _valid_native_id(str(scope.bot_id))
        or not _valid_native_id(native_id)
        or type(storage_id) is not int
        or storage_id == 0
        or not -_MAX_CANONICAL_ID - 1 <= storage_id <= _MAX_CANONICAL_ID
    ):
        return None
    try:
        raw = _profile_bytes(root, str(scope.bot_id), native_id, storage_id)
        data = json.loads(raw) if raw is not None else None
    except (OSError, ValueError, RecursionError):
        return None

    if not isinstance(data, dict) or type(data.get("version")) is not int:
        return None
    persona, preferences = data.get("persona"), data.get("preferences")
    if (
        data["version"] != 1
        or not isinstance(persona, dict)
        or not isinstance(preferences, dict)
    ):
        return None
    return TelegramPrivateProfile(persona=persona, preferences=preferences)
