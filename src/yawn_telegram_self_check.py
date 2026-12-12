"""Read-only startup checks: only configured groups and fixed diagnostic labels."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_GROUP_LIMIT = 5
_CONFIG_LENGTH_LIMIT = 256
# Telegram chat IDs are integers with at most 52 significant bits.
_MAX_CHAT_ID = (1 << 52) - 1
_GROUP_ID = re.compile(r"-[1-9][0-9]{0,15}")
_ROLE_TIMEOUT_SECONDS = 3.0

AdminState = Literal["admin", "not_admin", "unknown"]


def parse_self_check_groups(value: object) -> tuple[int, ...] | None:
    """Parse a bounded, ordered allowlist; never partially accept invalid input."""
    if value is None:
        return ()
    if not isinstance(value, str) or len(value) > _CONFIG_LENGTH_LIMIT:
        return None
    if not value.strip(" \t"):
        return ()
    groups: dict[int, None] = {}
    for item in value.split(","):
        raw_id = item.strip(" \t")
        if not _GROUP_ID.fullmatch(raw_id) or int(raw_id) < -_MAX_CHAT_ID:
            return None
        groups[int(raw_id)] = None
        if len(groups) > _GROUP_LIMIT:
            return None
    return tuple(groups)


def parse_capture_target(value: object) -> tuple[str, int] | None:
    """One explicitly enrolled bot and group; reuse the diagnostic ID bounds."""
    if not isinstance(value, str):
        return None
    bot, sep, group = value.partition(":")
    if not sep or not re.fullmatch(r"[1-9][0-9]{0,15}", bot):
        return None
    groups = parse_self_check_groups(group)
    if groups is None or len(groups) != 1 or group != str(groups[0]):
        return None
    return (bot, groups[0])


def parse_capture_targets(value: object) -> tuple[tuple[str, int], ...]:
    """Fail closed on an invalid roster; each room binds to exactly one Bot."""
    if not isinstance(value, str) or len(value) > _CONFIG_LENGTH_LIMIT:
        return ()
    rooms: dict[int, str] = {}
    for raw in value.split(","):
        target = parse_capture_target(raw.strip(" \t"))
        if target is None:
            return ()
        bot, room = target
        if room in rooms:
            return ()
        rooms[room] = bot
        if len(rooms) > _GROUP_LIMIT:
            return ()
    return tuple((bot, room) for room, bot in rooms.items())


def privacy_state(value: object) -> Literal["disabled", "enabled", "unknown"]:
    """Map getMe.can_read_all_group_messages, without guessing when absent."""
    if value is True:
        return "disabled"
    if value is False:
        return "enabled"
    return "unknown"


async def _read_role(
    group: int, get_role: Callable[[int], Awaitable[object]]
) -> AdminState:
    try:
        status = await asyncio.wait_for(get_role(group), _ROLE_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 -- SDK errors may embed tokens or chat IDs.
        return "unknown"
    if not isinstance(status, str):
        return "unknown"
    if status in ("administrator", "creator"):
        return "admin"
    if status in ("member", "restricted", "left", "kicked"):
        return "not_admin"
    return "unknown"


async def check_group_roles(
    groups: tuple[int, ...], get_role: Callable[[int], Awaitable[object]]
) -> dict[int, AdminState] | None:
    """Check configured groups and keep room-specific results internally."""
    if len(groups) > _GROUP_LIMIT or not all(
        type(group) is int and -_MAX_CHAT_ID <= group < 0 for group in groups
    ):
        return None
    keys = tuple(dict.fromkeys(groups))
    roles = await asyncio.gather(*(_read_role(group, get_role) for group in keys))
    return dict(zip(keys, roles, strict=True))


def aggregate_group_roles(
    roles: dict[int, AdminState] | None,
) -> Literal["not_configured", "admin", "not_admin", "unknown"]:
    """Return a diagnostic label without exposing any group identifiers."""
    if roles is None:
        return "unknown"
    if not roles:
        return "not_configured"
    if "not_admin" in roles.values():
        return "not_admin"
    if "unknown" in roles.values():
        return "unknown"
    return "admin"


async def check_group_admin(
    groups: tuple[int, ...], get_role: Callable[[int], Awaitable[object]]
) -> Literal["not_configured", "admin", "not_admin", "unknown"]:
    """Aggregate bounded, concurrent lookups; never expose IDs or API responses."""
    return aggregate_group_roles(await check_group_roles(groups, get_role))
