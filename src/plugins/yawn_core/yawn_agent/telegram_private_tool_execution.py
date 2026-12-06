"""Explicit local dispatch for the audited Telegram text toolbox only."""

from __future__ import annotations

from datetime import timezone
from math import isfinite
from typing import TYPE_CHECKING, Any

from . import private_toolbox as box
from .telegram_private_tool_filter import (
    telegram_private_toolbox_parameter_names,
    telegram_private_toolbox_schema,
)
from .tool_args import ToolArgumentError, validate_tool_arguments

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from src.plugins.yawn_core.platform.identity import ChatIdentity

    from .private_tools import PrivateTool

_MAX_OPTION_CHARS = 120
_UNAVAILABLE = "Telegram 私聊暂不支持这个工具或操作。"
_INVALID = "小工具的参数无效或超出范围，请检查后再试。"


def run_telegram_private_text_tool(
    chat: ChatIdentity,
    available: Iterable[PrivateTool],
    name: str,
    args: object,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Call only from an already authorized private turn; never grants access.

    Does not use a QQ context, database, provider, Bot, or generic dispatcher.
    Denies aliases and wrapper calls; validate the canonical tool here even
    when the caller has already advertised its schema.
    """
    if name != "toolbox" or type(args) is not dict or type(args.get("op")) is not str:
        return {"error": _UNAVAILABLE}
    schema = telegram_private_toolbox_schema(chat, available)
    op = args["op"]
    if schema is None:
        return {"error": _UNAVAILABLE}
    properties = schema["function"]["parameters"]["properties"]
    if op not in properties["op"]["enum"]:
        return {"error": _UNAVAILABLE}
    allowed = {"op": properties["op"]}
    allowed.update(
        (key, properties[key]) for key in telegram_private_toolbox_parameter_names(op)
    )
    if any(type(key) is not str or key not in allowed for key in args):
        return {"error": _INVALID}
    try:
        cleaned = validate_tool_arguments(name, allowed, ("op",), args)
        return _run(op, cleaned, now)
    except (ToolArgumentError, ValueError, ArithmeticError, RecursionError):
        # Never echo raw arguments or exception text into model or chat.
        return {"error": _INVALID}


def _run(op: str, values: dict[str, Any], now: datetime) -> dict[str, Any]:  # noqa: PLR0911
    today = now.date()
    if op == "calc":
        result = box.calculate(values.get("expression", ""))
        return result if type(result["result"]) in {int, float} else {"error": _INVALID}
    if op == "convert":
        return _convert(values)
    if op == "date_diff":
        return box.date_diff(values.get("start", "今天"), values.get("end", ""), today)
    if op == "date_add":
        return box.date_add(values.get("start", "今天"), values.get("days", 0), today)
    if op == "dice":
        return box.roll_dice(values.get("sides", 6), values.get("count", 1))
    if op == "coin":
        return box.flip_coin()
    if op == "pick":
        options = values.get("options", [])
        if any(
            type(item) is not str or len(item) > _MAX_OPTION_CHARS for item in options
        ):
            return {"error": _INVALID}
        return box.pick_one(options)
    if op == "world_time" and now.utcoffset() is not None:
        return box.world_time(values.get("place", ""), now.astimezone(timezone.utc))
    return {"error": _INVALID}


def _convert(values: dict[str, Any]) -> dict[str, Any]:
    value = values.get("value")
    if value is None or not isfinite(value):
        return {"error": _INVALID}
    result = box.convert(value, values.get("from_unit", ""), values.get("to_unit", ""))
    return result if isfinite(result["result"]) else {"error": _INVALID}
