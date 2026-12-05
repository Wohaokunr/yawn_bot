"""Eligibility metadata for Telegram private text tools; not a dispatcher."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .private_tools import PrivateTool


# Explicit operation audit, not an allowlist of tool families. Among existing
# toolbox operations, fortune uses a numeric user ID without a platform key.
_STATELESS_OPS = frozenset(
    {"calc", "convert", "date_diff", "date_add", "dice", "coin", "pick", "world_time"}
)


def telegram_private_toolbox_ops(
    chat: ChatIdentity, available: Iterable[PrivateTool]
) -> tuple[str, ...]:
    """Return only the stateless operations in the caller's already-filtered catalog.

    Do not advertise the original toolbox schema or description: both also
    mention identity-dependent operations. This query does not enable an agent.
    """
    if (
        not isinstance(chat, ChatIdentity)
        or chat.platform is not Platform.TELEGRAM
        or chat.kind is not IdentityKind.USER
    ):
        return ()
    matches = [tool for tool in available if tool.name == "toolbox"]
    if len(matches) != 1:
        return ()
    (tool,) = matches
    if tool.writes is not False or tool.required != ("op",):
        return ()
    selector = tool.properties.get("op")
    if not isinstance(selector, dict) or selector.get("type") != "string":
        return ()
    declared = selector.get("enum")
    if not isinstance(declared, list) or any(type(op) is not str for op in declared):
        return ()
    return tuple(dict.fromkeys(op for op in declared if op in _STATELESS_OPS))


def telegram_private_text_call_eligible(
    chat: ChatIdentity, available: Iterable[PrivateTool], name: str, args: object
) -> bool:
    """Filter a canonical leaf call; argument validation and access checks still apply.

    Never unwrap or resolve aliases here. A future use_tool path must check the
    canonical inner call before execution, not the wrapper name.
    """
    if name != "toolbox" or not isinstance(args, dict):
        return False
    op = args.get("op")
    return type(op) is str and op in telegram_private_toolbox_ops(chat, available)
