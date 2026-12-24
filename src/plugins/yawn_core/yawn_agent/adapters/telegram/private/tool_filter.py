"""Eligibility metadata for Telegram private text tools; not a dispatcher."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.plugins.yawn_core.yawn_agent.private.tools import PrivateTool


# Explicit operation audit, not an allowlist of tool families. Among existing
# toolbox operations, fortune uses a numeric user ID without a platform key.
_STATELESS_OPERATIONS = {
    "calc": ("算式", ("expression",)),
    "convert": ("单位换算", ("value", "from_unit", "to_unit")),
    "date_diff": ("日期差", ("start", "end")),
    "date_add": ("日期加减", ("start", "days")),
    "dice": ("骰子", ("sides", "count")),
    "coin": ("硬币", ()),
    "pick": ("随机选择", ("options",)),
    "world_time": ("世界时间", ("place",)),
}


def telegram_private_toolbox_parameter_names(op: str) -> tuple[str, ...]:
    """Return only the parameter names for an audited operation."""
    entry = _STATELESS_OPERATIONS.get(op)
    return () if entry is None else entry[1]


def telegram_private_toolbox_ops(
    chat: ChatIdentity, available: Iterable[PrivateTool]
) -> tuple[str, ...]:
    """Return only the stateless operations in the caller's already-filtered catalog.

    For a model-facing definition use the independent Telegram projection below.
    This query does not enable an agent.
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
    return tuple(dict.fromkeys(op for op in declared if op in _STATELESS_OPERATIONS))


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


def telegram_private_toolbox_schema(
    chat: ChatIdentity, available: Iterable[PrivateTool]
) -> dict[str, Any] | None:
    """Build one detached model-facing schema from the filtered catalog.

    Keep only audited operations and their parameters. Do not reuse the QQ
    description or prompt overrides. This is an advertisement, not execution
    authorization; callers must still validate the canonical leaf invocation.
    """
    pool = tuple(available)
    operations = telegram_private_toolbox_ops(chat, pool)
    if not operations:
        return None
    tool = next(item for item in pool if item.name == "toolbox")
    descriptions: list[str] = []
    selected: list[str] = []
    properties: dict[str, Any] = {}
    for op in operations:
        label, _ = _STATELESS_OPERATIONS[op]
        keys = telegram_private_toolbox_parameter_names(op)
        if not all(isinstance(tool.properties.get(key), dict) for key in keys):
            continue
        selected.append(op)
        descriptions.append(f"{op} {label}")
        for key in keys:
            properties[key] = deepcopy(tool.properties[key])
    if not selected:
        return None
    return {
        "type": "function",
        "function": {
            "name": "toolbox",
            "description": "Telegram 私聊文字小工具：" + "、".join(descriptions),
            "parameters": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": selected},
                    **properties,
                },
                "required": ["op"],
                "additionalProperties": False,
            },
        },
    }
