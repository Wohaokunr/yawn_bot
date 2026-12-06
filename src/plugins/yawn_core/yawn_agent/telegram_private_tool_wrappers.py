"""Bounded open_tools/use_tool for an already-authorized Telegram turn only."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .telegram_private_tool_execution import run_telegram_private_text_tool
from .telegram_private_tool_filter import telegram_private_toolbox_schema

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from src.plugins.yawn_core.platform.identity import ChatIdentity

    from .private_tools import PrivateTool

_UNSUPPORTED = "Telegram 私聊当前没有这个工具或工具族。"
_BAD_FORMAT = "工具参数格式不正确。"


def run_telegram_private_tool_wrapper(
    chat: ChatIdentity,
    available: Iterable[PrivateTool],
    name: str,
    args: object,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Show one local toolbox or invoke an audited leaf; never recurse.

    The caller owns authorization for the exact turn and supplies its current
    filtered catalog each time. Opening a tool never grants permission for a
    future call. No QQ catalog, proxy, model, or Bot is used here.
    """
    if name == "open_tools":
        return _open_toolbox(chat, available, args)

    if name != "use_tool":
        return {"error": _UNSUPPORTED}
    if (
        type(args) is not dict
        or args.keys() != {"tool", "args"}
        or type(args["tool"]) is not str
        or type(args["args"]) is not dict
    ):
        return {"error": _BAD_FORMAT}
    if args["tool"] != "toolbox":
        return {"error": _UNSUPPORTED}
    return run_telegram_private_text_tool(
        chat, available, "toolbox", args["args"], now=now
    )


def _open_toolbox(
    chat: ChatIdentity, available: Iterable[PrivateTool], args: object
) -> dict[str, Any]:
    if type(args) is not dict or args.keys() != {"family"}:
        return {"error": _BAD_FORMAT}
    if type(args["family"]) is not str or args["family"] != "toolbox":
        return {"error": _UNSUPPORTED}
    schema = telegram_private_toolbox_schema(chat, available)
    return {"tools": [schema]} if schema is not None else {"error": _UNSUPPORTED}
