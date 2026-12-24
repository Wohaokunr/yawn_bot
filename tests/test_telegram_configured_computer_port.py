"""Configured Telegram turns dispatch computer tools through the existing QQ Agent."""

from __future__ import annotations

import json
from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_sandbox_disclosure_and_dispatch_require_fresh_explicit_admission(  # noqa: PLR0915 - one authorized matcher scenario
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.private import computer as private_computer
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    first = Event.parse_event(_update("先别打开"))
    opt_in = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{first.get_user_id()}:{_STORAGE_ID}"
        ),
        "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_INBOX": "1",
    }
    permissions: list[bool] = []
    calls: list[dict[str, Any]] = []

    async def execute(name: str, args: dict[str, Any], **ports: Any) -> dict[str, Any]:
        assert name == "computer_files" and args == {"action": "list"}
        scope = ports["telegram_scope"]
        assert scope.bot_id == int(bot.self_id)
        assert scope.actor.user.platform_id == first.get_user_id()
        assert scope.actor.storage_user_id == _STORAGE_ID
        authorized = await ports["before_attempt"]()
        permissions.append(authorized)
        if authorized:
            calls.append(args)
            return {"files": [{"ref": "sandbox:inbox/report.txt"}]}
        raise ToolError("未授权")

    monkeypatch.setattr(private_computer, "execute_computer_tool", execute)

    async def complete(
        messages: Any, tools: Any, **_kwargs: Any
    ) -> ChatCompletionMessage:
        turn = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if messages[-1]["role"] == "tool":
            payload = json.loads(messages[-1]["content"])
            assert payload["ok"] is (turn == "列我的文件")
            if turn == "列我的文件":
                assert (
                    payload["result"]["files"][0]["ref"] == "sandbox:inbox/report.txt"
                )
            return ChatCompletionMessage(role="assistant", content="收到")
        use = next(s for s in tools if s["function"]["name"] == "use_tool")["function"]
        names = use["parameters"]["properties"]["tool"]["enum"]
        if turn == "先别打开":
            assert "computer_files" not in names and "computer_kits" not in names
            return ChatCompletionMessage(role="assistant", content="未开虚拟电脑工具")
        assert "computer_files" in names and "computer_kits" in names
        assert "run_code" not in names and "computer_do" not in names
        if turn == "取件前撤销":
            config.pop(opt_in)
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "scoped-computer",
                        "type": "function",
                        "function": {
                            "name": "use_tool",
                            "arguments": json.dumps(
                                {
                                    "tool": "computer_files",
                                    "args": {
                                        "action": "delete"
                                        if turn == "不能删"
                                        else "list"
                                    },
                                }
                            ),
                        },
                    }
                ],
            }
        )

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    try:
        await bot.handle_event(first)
        config[opt_in] = "1"
        await bot.handle_event(Event.parse_event(_update("列我的文件")))
        await bot.handle_event(Event.parse_event(_update("不能删")))
        await bot.handle_event(Event.parse_event(_update("取件前撤销")))
    finally:
        matcher.destroy()
    assert calls == [{"action": "list"}]
    assert permissions == [True, False]
