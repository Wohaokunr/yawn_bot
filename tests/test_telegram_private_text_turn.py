"""Exercise a complete tool-assisted Telegram turn without any network."""

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

import pytest
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_tool_filter import catalog, platform

__all__ = ["catalog", "platform"]

_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


@pytest.fixture
def run(catalog: Any) -> Any:
    from src.plugins.yawn_core.yawn_agent.telegram_private_agent_identity import (
        TelegramPrivateAgentIdentity,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_history import (
        TelegramPrivateTextHistory,
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_text_turn import (
        run_telegram_private_text_with_history,
    )

    _, tools, chat = catalog

    async def invoke(complete: Any, *, target: Any = chat) -> Any:
        key = TelegramTextHistoryKey(12, TelegramPrivateAgentIdentity(target, -170))
        return await run_telegram_private_text_with_history(
            key,
            TelegramPrivateTextHistory(),
            "计算 29 + 13",
            tools.available_tools(computer=False),
            now=_NOW,
            complete=complete,
        )

    return invoke


def _call(call_id: str, name: str, args: str) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


@pytest.mark.asyncio
async def test_model_can_open_use_and_answer_without_history(run: Any) -> None:
    choices: list[str] = []
    responses = iter(
        [
            ChatCompletionMessage(
                role="assistant",
                tool_calls=[
                    _call("open", "open_tools", '{"family":"toolbox"}'),
                ],
            ),
            ChatCompletionMessage(
                role="assistant",
                tool_calls=[
                    _call(
                        "use",
                        "use_tool",
                        '{"tool":"toolbox","args":{"op":"calc","expression":"29+13"}}',
                    ),
                ],
            ),
            ChatCompletionMessage(role="assistant", content="结果是 42。"),
        ]
    )

    async def complete(messages: Any, tools: Any, *, tool_choice: str) -> Any:
        choices.append(tool_choice)
        assert messages[0] == {"role": "user", "content": "计算 29 + 13"}
        if len(choices) == 1:
            assert len(messages) == 1
            assert [tool["function"]["name"] for tool in tools] == [
                "open_tools",
                "use_tool",
            ]
        elif len(choices) == 2:  # noqa: PLR2004
            assert messages[-1]["tool_call_id"] == "open"
            assert "fortune" not in messages[-1]["content"]
        else:
            assert not tools and messages[-1]["tool_call_id"] == "use"
            assert json.loads(messages[-1]["content"])["result"] == 42  # noqa: PLR2004
        return next(responses)

    result = await run(complete)
    assert result.text == "结果是 42。" and result.notice is None
    assert choices == ["auto", "auto", "none"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["missing", "timeout", "wrong-tool", "duplicate", "over-budget"]
)
async def test_fails_closed_on_malformed_or_unavailable_model(
    run: Any, failure: str
) -> None:
    count = 0

    async def complete(_messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        nonlocal count
        count += 1
        assert tool_choice in {"auto", "none"}
        if failure == "timeout":
            raise asyncio.TimeoutError
        name = "other_tool" if failure == "wrong-tool" else "open_tools"
        call_id = f"step{count}" if failure == "over-budget" else "repeat"
        return ChatCompletionMessage(
            role="assistant",
            tool_calls=[_call(call_id, name, '{"family":"toolbox"}')],
        )

    result = await run(None if failure == "missing" else complete)
    assert (
        result.text is None and result.notice and "private failure" not in result.notice
    )
    assert (
        count
        == {
            "missing": 0,
            "timeout": 1,
            "wrong-tool": 1,
            "duplicate": 2,
            "over-budget": 3,
        }[failure]
    )


@pytest.mark.asyncio
async def test_qq_never_reaches_the_provider(run: Any, platform: Any) -> None:
    async def never(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("wrong-platform input must not reach the model")

    qq = platform.ChatIdentity(platform.Platform.QQ, platform.IdentityKind.USER, "17")
    with pytest.raises(ValueError, match="Telegram"):
        await run(never, target=qq)
