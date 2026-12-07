"""One bounded Telegram text turn with an explicitly supplied completion."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from openai import APIError, APITimeoutError

from src.plugins.yawn_core.platform.identity import IdentityKind, Platform

from .private_turn_loop import run_private_turn_loop
from .telegram_private_profile import TelegramReplyLength
from .telegram_private_tool_filter import telegram_private_toolbox_schema
from .telegram_private_tool_wrappers import run_telegram_private_tool_wrapper

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from datetime import datetime

    from openai.types.chat import (
        ChatCompletionMessage,
        ChatCompletionMessageFunctionToolCallParam,
        ChatCompletionMessageParam,
        ChatCompletionToolParam,
    )

    from src.plugins.yawn_core.platform.identity import ChatIdentity

    from .private_tools import PrivateTool
    from .private_turn_loop import PrivateTurnRound
    from .telegram_private_history import (
        DeliveredTextPair,
        TelegramPrivateTextHistory,
        TelegramTextHistoryKey,
    )

_MAX_INPUT = 4096
_MAX_REPLY = 12_000
_MAX_ARGUMENTS = 4096
_MAX_CALLS = 4
_TOOL_ROUNDS = 2
_TIMEOUT = 20.0
_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")
_UNAVAILABLE = "私聊 Agent 暂时不可用。"
_EMPTY = "这次没有收到完整回复，请稍后再试。"


class TelegramCompletion(Protocol):
    async def __call__(
        self,
        messages: list[ChatCompletionMessageParam],
        tools: list[ChatCompletionToolParam],
        *,
        tool_choice: str,
    ) -> ChatCompletionMessage | None: ...


@dataclass(frozen=True, slots=True, repr=False)
class TelegramTextTurnResult:
    text: str | None = None
    notice: str | None = None
    authorization_lost: bool = False
    suggest_retry: bool = False


def is_bounded_telegram_text(text: str) -> bool:
    return bool(text.strip()) and len(text) <= _MAX_INPUT


async def run_telegram_private_text_turn(
    chat: ChatIdentity,
    text: str,
    available: Iterable[PrivateTool],
    *,
    now: datetime,
    complete: TelegramCompletion | None,
) -> TelegramTextTurnResult:
    """Caller must authorize the Telegram turn and provider before injecting it.

    No default client, history, storage, prompts from other scopes or message
    delivery. A failed turn returns a notice and does not consume the input.
    """
    return await _run_text_turn(chat, text, available, now, complete, prior=())


async def run_telegram_private_text_with_history(  # noqa: PLR0913
    key: TelegramTextHistoryKey,
    history: TelegramPrivateTextHistory,
    text: str,
    available: Iterable[PrivateTool],
    *,
    now: datetime,
    complete: TelegramCompletion | None,
    may_use_tools: Callable[[], Awaitable[bool]] | None = None,
    reply_length: TelegramReplyLength | None = None,
) -> TelegramTextTurnResult:
    """Opt in to one scoped history. The caller records only verified delivery."""
    return await _run_text_turn(
        key.actor.user,
        text,
        available,
        now,
        complete,
        prior=history.prior(key),
        may_use_tools=may_use_tools,
        reply_length=reply_length,
    )


async def _run_text_turn(  # noqa: PLR0913
    chat: ChatIdentity,
    text: str,
    available: Iterable[PrivateTool],
    now: datetime,
    complete: TelegramCompletion | None,
    *,
    prior: tuple[DeliveredTextPair, ...],
    may_use_tools: Callable[[], Awaitable[bool]] | None = None,
    reply_length: TelegramReplyLength | None = None,
) -> TelegramTextTurnResult:
    if (
        chat.platform is not Platform.TELEGRAM
        or chat.kind is not IdentityKind.USER
        or not is_bounded_telegram_text(text)
    ):
        return TelegramTextTurnResult(notice=_UNAVAILABLE)
    if complete is None:
        return TelegramTextTurnResult(notice=_UNAVAILABLE, suggest_retry=True)
    try:
        return await asyncio.wait_for(
            _turn(
                chat,
                _messages(text, prior, reply_length),
                tuple(available),
                now,
                complete,
                may_use_tools=may_use_tools,
            ),
            timeout=_TIMEOUT,
        )
    except (asyncio.TimeoutError, APITimeoutError):
        return TelegramTextTurnResult(
            notice="私聊 Agent 回复超时，请稍后再试。", suggest_retry=True
        )
    except (OSError, APIError):
        return TelegramTextTurnResult(notice=_UNAVAILABLE, suggest_retry=True)


def _messages(
    current: str,
    prior: tuple[DeliveredTextPair, ...],
    reply_length: TelegramReplyLength | None,
) -> list[ChatCompletionMessageParam]:
    messages: list[ChatCompletionMessageParam] = []
    if reply_length is TelegramReplyLength.BRIEF:
        messages.append({"role": "system", "content": "尽量简洁地回答，保留关键信息。"})
    elif reply_length is TelegramReplyLength.DETAILED:
        messages.append(
            {"role": "system", "content": "适当展开说明，并保留必要的上下文。"}
        )
    for pair in prior:
        messages.append({"role": "user", "content": pair.user})
        messages.append({"role": "assistant", "content": pair.assistant})
    messages.append({"role": "user", "content": current})
    return messages


async def _turn(  # noqa: PLR0913 - keep provider and authorization explicit
    chat: ChatIdentity,
    messages: list[ChatCompletionMessageParam],
    pool: tuple[PrivateTool, ...],
    now: datetime,
    complete: TelegramCompletion,
    *,
    may_use_tools: Callable[[], Awaitable[bool]] | None,
) -> TelegramTextTurnResult:
    allowed = telegram_private_toolbox_schema(chat, pool) is not None
    seen: set[str] = set()

    def execute(name: str, args: object) -> dict[str, Any]:
        return run_telegram_private_tool_wrapper(chat, pool, name, args, now=now)

    authorization_lost = False

    async def complete_round(
        round_state: PrivateTurnRound,
    ) -> ChatCompletionMessage | None:
        tools_on = allowed and not round_state.final
        result = await complete(
            messages.copy(),
            _tool_schemas() if tools_on else [],
            tool_choice="auto" if tools_on else "none",
        )
        if result is not None and result.tool_calls and not tools_on:
            return None
        return result

    async def apply_tools(message: ChatCompletionMessage) -> bool:
        nonlocal authorization_lost
        if may_use_tools is not None and await may_use_tools() is not True:
            authorization_lost = True
            return False
        return _append_round(messages, execute, message, seen)

    reply = (
        await run_private_turn_loop(
            max_tool_rounds=_TOOL_ROUNDS,
            complete=complete_round,
            run_tools=apply_tools,
        )
    ).strip()
    if authorization_lost:
        return TelegramTextTurnResult(authorization_lost=True)
    if reply and len(reply) <= _MAX_REPLY:
        return TelegramTextTurnResult(text=reply)
    return TelegramTextTurnResult(notice=_EMPTY)


def _tool_schemas() -> list[ChatCompletionToolParam]:
    return [
        {
            "type": "function",
            "function": {
                "name": "open_tools",
                "description": "查看当前 Telegram 私聊文字工具箱。",
                "parameters": {
                    "type": "object",
                    "properties": {"family": {"type": "string", "enum": ["toolbox"]}},
                    "required": ["family"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "use_tool",
                "description": "调用 Telegram 私聊文字工具箱中列出的操作。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "tool": {"type": "string", "enum": ["toolbox"]},
                        "args": {"type": "object"},
                    },
                    "required": ["tool", "args"],
                    "additionalProperties": False,
                },
            },
        },
    ]


def _append_round(
    messages: list[ChatCompletionMessageParam],
    execute: Callable[[str, object], dict[str, Any]],
    result: ChatCompletionMessage,
    seen: set[str],
) -> bool:
    calls = result.tool_calls or []
    if len(calls) > _MAX_CALLS:
        return False
    request_calls: list[ChatCompletionMessageFunctionToolCallParam] = []
    answers: list[ChatCompletionMessageParam] = []
    ids = set(seen)
    for call in calls:
        if call.type != "function" or not _CALL_ID.fullmatch(call.id) or call.id in ids:
            return False
        function = call.function
        name, raw = function.name, function.arguments
        if name not in {"use_tool", "open_tools"} or len(raw) > _MAX_ARGUMENTS:
            return False
        ids.add(call.id)
        request_calls.append(
            {
                "id": call.id,
                "type": "function",
                "function": {"name": name, "arguments": raw},
            }
        )
    for item in request_calls:
        function = item["function"]
        args = _decode_args(function["arguments"])
        answer = execute(function["name"], args)
        answers.append(
            {
                "role": "tool",
                "tool_call_id": item["id"],
                "content": json.dumps(answer, ensure_ascii=True, allow_nan=False),
            }
        )
    seen.update(ids)
    messages.append({"role": "assistant", "content": None, "tool_calls": request_calls})
    messages.extend(answers)
    return True


def _decode_args(raw: str) -> object:
    try:
        return json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        msg = "工具参数含重复字段"
        raise ValueError(msg)
    return result
