"""Ordinary configured Telegram turns reuse the original private sticker tool."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_scoped_private_sticker_search import _row, _seed
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]

_QUERY = "晚安"
_REQUEST = f"请帮我查找我的表情包：{_QUERY}"
_LABEL = "裹被子的困团"


def _call(call_id: str, name: str, args: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


def _search(call_id: str, query: str) -> dict[str, object]:
    return _call(
        call_id,
        "use_tool",
        {"tool": "stickers", "args": {"action": "search", "query": query}},
    )


@pytest.mark.asyncio
async def test_configured_matcher_scoped_search_uses_literal_request_and_no_history(  # noqa: PLR0915
    pilot: Any, chat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import sticker_send
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        text_pilot as telegram_private_text_pilot,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        sticker_tool as private_sticker_tool,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(
        private_agent_config, "private_agent_tool_disclosure", "progressive"
    )
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    monkeypatch.setattr(private_sticker_tool, "load_settings", StickerSettings)
    qq = Mock(side_effect=AssertionError("must not read QQ or send any sticker"))
    monkeypatch.setattr(private_sticker_tool, "available_stickers", qq)
    scope = _scope(bot.self_id)
    root = sticker_send.telegram_private_sticker_root(scope)
    assert root is not None
    _seed(
        root,
        [
            _row("own", _LABEL, tags=[_QUERY]),
            _row("pending", "仅待审标签", tags=[_QUERY], status="pending"),
            _row("group", "只有群可见", tags=[_QUERY], groups=[-99]),
        ],
    )
    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    outbound = "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
        outbound: "1",
    }
    revoke = False
    expect_catalog = False
    original = telegram_private_text_pilot.scoped_sticker_search
    visits = []

    async def guarded(*args: Any, **kwargs: Any) -> dict[str, Any]:
        visits.append(args[0])
        if revoke:
            config[enrollment] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
        return await original(*args, **kwargs)

    monkeypatch.setattr(telegram_private_text_pilot, "scoped_sticker_search", guarded)
    results: list[list[dict[str, Any]]] = []

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        flat = json.dumps(messages, ensure_ascii=False)
        assert "仅待审标签" not in flat and "只有群可见" not in flat
        if messages[-1]["role"] == "tool":
            result = [
                json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"
            ]
            results.append(result)
            text = f"查到：{_LABEL}。" if result[2]["ok"] else "原请求不可用。"
            return ChatCompletionMessage(role="assistant", content=text)
        assert _LABEL not in flat
        visible = next(
            tool["function"]["parameters"]["properties"]["tool"]["enum"]
            for tool in tools
            if tool["function"]["name"] == "use_tool"
        )
        assert ("stickers" in visible) is expect_catalog
        if not expect_catalog:
            return ChatCompletionMessage(role="assistant", content="普通回复。")
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    _call("dir", "open_tools", {"family": "stickers"}),
                    _search("wrong-query", "别的标签"),
                    _search("literal-query", _QUERY),
                    _call(
                        "list-mine",
                        "use_tool",
                        {"tool": "stickers", "args": {"action": "mine"}},
                    ),
                ],
            }
        )

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    try:
        expect_catalog = True
        await bot.handle_event(Event.parse_event(_update(_REQUEST)))
        assert sent[-1]["text"] == f"查到：{_LABEL}。"
        expect_catalog = False
        await bot.handle_event(Event.parse_event(_update("说点别的吧")))
        assert sent[-1]["text"] == "普通回复。"
        forwarded = _update(_REQUEST)
        forwarded["message"]["forward_origin"] = {
            "type": "hidden_user",
            "sender_user_name": "sample",
            "date": 1,
        }
        await bot.handle_event(Event.parse_event(forwarded))
        retry = _update("/重试")
        retry["message"]["message_id"] = 20
        retry["message"]["reply_to_message"] = _update(_REQUEST)["message"]
        await bot.handle_event(Event.parse_event(retry))
        assert sent[-1]["text"] == "请重新发送你的表情包查询。"
        config[outbound] = "0"
        await bot.handle_event(Event.parse_event(_update(_REQUEST)))
        assert sent[-1]["text"] == "普通回复。"
        config[outbound] = "1"
        expect_catalog = revoke = True
        count = len(sent)
        await bot.handle_event(Event.parse_event(_update(_REQUEST)))
        assert len(sent) == count
    finally:
        matcher.destroy()

    assert visits == [scope, scope]
    granted, denied = results
    (leaf,) = granted[0]["result"]["tools"]
    assert (
        leaf["tool"] == "stickers"
        and leaf["args"] == "action*: search; query*: 文本≤20"
    )
    assert granted[2]["result"]["found"] == [{"name": _LABEL, "tags": [_QUERY]}]
    assert {granted[1]["error_code"], granted[3]["error_code"]} == {"invalid_args"}
    assert denied[2]["error_code"] == "permission"
    qq.assert_not_called()
