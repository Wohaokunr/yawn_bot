"""Verify the production Telegram private model route with a synthetic client."""

from types import SimpleNamespace
from typing import Any

import pytest
from openai.types.chat import ChatCompletion
from test_telegram_private_text_turn import _call, catalog, platform, run

__all__ = ["catalog", "platform", "run"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("switch", "has_key"), [(True, True), (False, True), (True, False)]
)
async def test_private_deepseek_routes_only_the_telegram_dialogue(
    run: Any,
    switch: bool,  # noqa: FBT001
    has_key: bool,  # noqa: FBT001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core import deepseek, llm
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap,
    )

    assert not deepseek.DeepSeekConfig().deepseek_telegram_private
    assert not deepseek.DeepSeekConfig().deepseek_telegram_group
    monkeypatch.setattr(deepseek, "api_key", lambda: "fixture" if has_key else None)
    monkeypatch.setattr(deepseek.config, "deepseek_qq_private", True)
    monkeypatch.setattr(deepseek.config, "deepseek_telegram_group", True)
    monkeypatch.setattr(deepseek.config, "deepseek_telegram_private", switch)
    original = llm.resolve_llm_request("agent_dialogue")
    core = llm.resolve_llm_request("core_chat")
    use_deepseek = switch and has_key
    providers: list[str] = []
    requests: list[dict[str, Any]] = []

    async def create(**kwargs: Any) -> ChatCompletion:
        requests.append(kwargs)
        message = (
            {
                "role": "assistant",
                "reasoning_content": "synthetic tool context",
                "tool_calls": [_call("open", "open_tools", '{"tool":"toolbox"}')],
            }
            if len(requests) == 1
            else {"role": "assistant", "content": "完成"}
        )
        return ChatCompletion.model_validate(
            {
                "id": "fixture",
                "object": "chat.completion",
                "model": kwargs["model"],
                "created": 0,
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if len(requests) == 1 else "stop",
                    }
                ],
            }
        )

    def client(provider: str) -> Any:
        providers.append(provider)
        assert deepseek.in_dialogue_turn("telegram") == use_deepseek
        assert not deepseek.in_qq_turn()
        assert llm.resolve_llm_request("core_chat") == core
        return SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )

    monkeypatch.setattr(llm, "get_client", client)
    result = await run(pilot_bootstrap._complete)
    assert result.text == "完成"
    assert providers == [deepseek.PROVIDER if use_deepseek else original.provider] * 2
    assert [req["model"] for req in requests] == [
        deepseek.MODEL if use_deepseek else original.model
    ] * 2
    replay = next(msg for msg in requests[-1]["messages"] if msg["role"] == "assistant")
    assert replay.get("reasoning_content") == (
        "synthetic tool context" if use_deepseek else None
    )
    assert llm.resolve_llm_request("agent_dialogue") == original
