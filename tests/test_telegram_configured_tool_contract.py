"""Exercise the configured pilot through the SDK dispatcher and provider seam."""

import json
from types import SimpleNamespace
from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]


def _provider_response(message: ChatCompletionMessage) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=None)]
    )


def _tool_call(call_id: str, name: str, args: dict[str, Any]) -> SimpleNamespace:
    return _provider_response(
        ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            }
        )
    )


def _completion_text(text: str) -> SimpleNamespace:
    return _provider_response(ChatCompletionMessage(role="assistant", content=text))


@pytest.mark.asyncio
async def test_configured_dispatch_limits_toolbox_and_keeps_delivered_history(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    initial = Event.parse_event(_update("查看文字工具"))
    user_id = initial.get_user_id()
    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"99:{user_id}:{_STORAGE_ID}",
    }
    requests: list[dict[str, Any]] = []
    responses = iter(
        [
            _tool_call("discover", "open_tools", {"family": "computer"}),
            _tool_call(
                "deny", "use_tool", {"tool": "toolbox", "args": {"op": "fortune"}}
            ),
            _completion_text("这个工具当前不可用。"),
            _completion_text("我记得上一轮。"),
        ]
    )

    async def provider_create(**kwargs: Any) -> SimpleNamespace:
        requests.append(kwargs)
        return next(responses)

    provider = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=provider_create))
    )

    def resolve(task: Any) -> boot.llm.LLMRequestConfig:
        assert task == "agent_dialogue"
        return boot.llm.LLMRequestConfig(
            task=task,
            profile="default",
            provider="synthetic",
            model="synthetic",
            thinking="auto",
            multimodal="auto",
        )

    def unexpected_observer(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("Telegram private prompts cannot enter shared payload observers")

    monkeypatch.setattr(boot.llm, "resolve_llm_request", resolve)
    monkeypatch.setattr(boot.llm, "_observe", unexpected_observer)
    monkeypatch.setattr(boot.llm, "get_client", lambda _provider: provider)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config
    )
    assert matcher is not None
    try:
        # An identical native/storage identity on a different Bot is not enrolled.
        await bot.handle_event(initial)
        assert not requests and not sent
        config[enrollment] = f"{bot.self_id}:{user_id}:{_STORAGE_ID}"
        await bot.handle_event(initial)
        await bot.handle_event(Event.parse_event(_update("继续")))
    finally:
        matcher.destroy()

    first, discovery, denial, followup = requests
    assert [item["function"]["name"] for item in first["tools"]] == [
        "open_tools",
        "use_tool",
    ]
    payload = json.loads(discovery["messages"][-1]["content"])
    assert payload["ok"] is True and payload["result"]["family"] == "computer"
    (tool,) = payload["result"]["tools"]
    assert tool["tool"] == "toolbox"
    assert "calc" in tool["args"] and "fortune" not in tool["args"]
    assert "error" in json.loads(denial["messages"][-1]["content"])
    assert "tools" not in denial and "tool_choice" not in denial
    assert [m for m in followup["messages"] if m["role"] != "system"] == [
        {"role": "user", "content": "查看文字工具"},
        {"role": "assistant", "content": "这个工具当前不可用。"},
        {"role": "user", "content": "继续"},
    ]
    assert [event["text"] for event in sent] == [
        "这个工具当前不可用。",
        "我记得上一轮。",
    ]
    assert sent[1]["time"] > sent[0]["time"]
