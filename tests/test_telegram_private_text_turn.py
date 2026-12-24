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
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramPrivateTextHistory,
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.text_turn import (
        run_telegram_private_text_with_history,
    )

    _, tools, chat = catalog

    async def invoke(complete: Any, *, target: Any = chat) -> Any:
        key = TelegramTextHistoryKey(
            12, agent_identity.TelegramPrivateAgentIdentity(target, -170)
        )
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
    from src.plugins.yawn_core.yawn_agent.private.prompt import PRIVATE_SHARED_ROLE

    choices: list[str] = []
    responses = iter(
        [
            ChatCompletionMessage(
                role="assistant",
                tool_calls=[
                    _call("open", "open_tools", '{"tool":"toolbox"}'),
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
        transcript = [entry for entry in messages if entry["role"] != "system"]
        assert transcript[0] == {"role": "user", "content": "计算 29 + 13"}
        if len(choices) == 1:
            assert len(transcript) == 1
            assert "Telegram 私聊" in messages[0]["content"]
            assert PRIVATE_SHARED_ROLE in messages[0]["content"]
            assert "QQ群" not in messages[0]["content"]
            assert [tool["function"]["name"] for tool in tools] == [
                "open_tools",
                "use_tool",
            ]
        elif len(choices) == 2:  # noqa: PLR2004
            assert messages[-1]["tool_call_id"] == "open"
            assert "fortune" not in messages[-1]["content"]
        else:
            assert not tools and messages[-1]["tool_call_id"] == "use"
            assert json.loads(messages[-1]["content"])["result"]["result"] == 42  # noqa: PLR2004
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
            tool_calls=[_call(call_id, name, '{"tool":"toolbox"}')],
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


@pytest.mark.asyncio
async def test_regular_turn_uses_shared_history_without_qq_anchor(
    catalog: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramPrivateTextHistory,
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.text_turn import (
        run_telegram_private_text_with_history,
    )
    from src.plugins.yawn_core.yawn_agent.private import cache as private_cache

    _, _, chat = catalog
    user = agent_identity.TelegramPrivateAgentIdentity(chat, -170)
    key = TelegramTextHistoryKey(12, user)
    other_bot = TelegramTextHistoryKey(13, user)
    history = TelegramPrivateTextHistory()
    history.record_delivered(key, "较早的一问", "a" * 90 + "不该带上" + "b" * 40)
    history.record_delivered(other_bot, "其它 Bot 的问题", "其它 Bot 的答案")
    monkeypatch.setattr(private_agent_config, "private_agent_history_message_chars", 70)
    before = dict(private_cache._ANCHORS)

    async def complete(messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        assert tool_choice == "none"
        history = [entry for entry in messages if entry["role"] != "system"]
        assert [entry["role"] for entry in history] == ["user", "assistant", "user"]
        assert history[0]["content"] == "较早的一问"
        assert "中间省略" in history[1]["content"]
        assert "不该带上" not in history[1]["content"]
        assert "其它 Bot" not in json.dumps(messages, ensure_ascii=False)
        assert history[-1]["content"] == "完整的本轮消息"
        return ChatCompletionMessage(role="assistant", content="收到。")

    result = await run_telegram_private_text_with_history(
        key, history, "完整的本轮消息", (), now=_NOW, complete=complete
    )
    assert result.text == "收到。"
    assert before == private_cache._ANCHORS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("open_tools", {"family": "groups"}),
        ("use_tool", {"tool": "toolbox", "args": {"op": "fortune"}}),
        ("use_tool", {"tool": "my_status", "args": {}}),
        ("use_tool", {"tool": "use_tool", "args": {"tool": "toolbox"}}),
    ],
)
async def test_original_dispatch_rejects_tools_outside_the_telegram_view(
    run: Any, name: str, args: dict[str, Any]
) -> None:
    sent_tool = False

    async def complete(messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        nonlocal sent_tool
        if not sent_tool:
            sent_tool = True
            assert tool_choice == "auto"
            return ChatCompletionMessage(
                role="assistant",
                tool_calls=[_call("assert-scope", name, json.dumps(args))],
            )
        response = json.loads(messages[-1]["content"])
        assert response["ok"] is False
        assert messages[-1]["tool_call_id"] == "assert-scope"
        assert "result" not in response
        return ChatCompletionMessage(role="assistant", content="此功能未启用。")

    result = await run(complete)
    assert result.text == "此功能未启用。"
