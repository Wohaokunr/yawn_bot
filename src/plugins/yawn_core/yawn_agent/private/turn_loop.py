"""Shared private Agent model/tool loop; callers own policy and outbound delivery."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterable

    from openai.types.chat import (
        ChatCompletionMessage,
        ChatCompletionMessageFunctionToolCallParam,
        ChatCompletionToolMessageParam,
    )


async def private_tool_replies(
    calls: Iterable[ChatCompletionMessageFunctionToolCallParam],
    execute: Callable[[str, str], Awaitable[str]],
) -> AsyncIterator[ChatCompletionToolMessageParam]:
    """Run the existing Agent's tool round against the caller's authorized port.

    Calls remain sequential and replies always match the original call IDs.
    The platform supplies the scoped dispatcher, not a second tool round.
    """
    for call in calls:
        function = call["function"]
        yield {
            "role": "tool",
            "tool_call_id": call["id"],
            "content": await execute(function["name"], function["arguments"]),
        }


@dataclass(frozen=True, slots=True)
class PrivateTurnRound:
    index: int
    final: bool
    stopped_early: bool


async def run_private_turn_loop(
    *,
    max_tool_rounds: int,
    complete: Callable[[PrivateTurnRound], Awaitable[ChatCompletionMessage | None]],
    run_tools: Callable[[ChatCompletionMessage], Awaitable[bool]],
    stop_tools: Callable[[], bool] | None = None,
    regenerate: Callable[[str], bool] | None = None,
) -> str:
    """Run a bounded private turn without assuming a platform or transport.

    Per-round input, provider failures and tool authorization stay with the
    caller. A rejected tool batch ends the turn rather than retrying it.
    """
    for index in range(max_tool_rounds + 1):
        stopped_early = index > 0 and stop_tools is not None and stop_tools()
        final = index == max_tool_rounds or stopped_early
        message = await complete(PrivateTurnRound(index, final, stopped_early))
        if message is None:
            break
        if getattr(message, "tool_calls", None) and not final:
            if not await run_tools(message):
                break
            continue
        text = str(getattr(message, "content", "") or "")
        if not final and regenerate is not None and regenerate(text):
            continue
        return text
    return ""
