"""Offline acceptance for Telegram writes through the existing private tool."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import _NOW, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]

_TITLE = "周五交报告"
_REQUEST = f"请帮我新增一条待办：{_TITLE}"
_OLD = "不应发给模型的旧日程"


def _call(call_id: str, name: str, args: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


def _add(call_id: str, title: str) -> dict[str, object]:
    return _call(
        call_id,
        "use_tool",
        {
            "tool": "todos",
            "args": {"action": "add", "content": title},
        },
    )


def _proposal(*calls: dict[str, object]) -> ChatCompletionMessage:
    return ChatCompletionMessage.model_validate(
        {"role": "assistant", "tool_calls": calls}
    )


def _event(text: str = _REQUEST, message_id: int = 11) -> Event:
    update = _update(text)
    update["message"]["message_id"] = message_id
    return Event.parse_event(update)


def _has_records(root: Path) -> bool:
    return any(root.rglob("*.json"))


def _leaves(tools: Any) -> list[str]:
    return next(
        (
            tool["function"]["parameters"]["properties"]["tool"]["enum"]
            for tool in tools
            if tool["function"]["name"] == "use_tool"
        ),
        [],
    )


@pytest.mark.asyncio
async def test_register_todo_matches_shared_leaf_and_commits_literal_once(  # noqa: PLR0915
    pilot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.private import organizer as private_organizer
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    results: list[list[dict[str, Any]]] = []
    model_inputs = []

    def forbid_qq(*_: object) -> None:
        pytest.fail("Telegram must not call the QQ todo store")

    monkeypatch.setattr(private_organizer, "todos", forbid_qq)

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        flat = json.dumps(messages, ensure_ascii=False)
        assert _OLD not in flat
        if messages[-1]["role"] == "tool":
            results.append(
                [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            )
            return ChatCompletionMessage(
                role="assistant", content="不采用模型的成功声称"
            )
        current = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        model_inputs.append(current)
        if current != _REQUEST:
            assert _TITLE not in flat and "todos" not in _leaves(tools)
            return ChatCompletionMessage(role="assistant", content="普通回复")
        assert "todos" in _leaves(tools)
        return _proposal(
            _call("directory", "open_tools", {"family": "assistant"}),
            _add("wrong", "模型试图替换标题"),
            _add("allowed", _TITLE),
            _add("repeat", _TITLE),
        )

    def register() -> Any:
        return register_private_text_pilot(
            build(complete, agenda_root=tmp_path), clock=lambda: _NOW
        )

    matcher = register()
    try:
        await bot.handle_event(_event(f"/待办 添加 {_OLD}"))
        await bot.handle_event(_event(message_id=20))
        assert sent[-1]["text"] == "已添加待办 #2。"
        assert "parse_mode" not in sent[-1]
        await bot.handle_event(_event("第一次普通问题", message_id=21))
    finally:
        matcher.destroy()

    matcher = register()
    try:
        await bot.handle_event(_event(message_id=20))
        assert "没有重复添加" in sent[-1]["text"]
        retry = _update("/重试")
        retry["message"]["message_id"] = 22
        retry["message"]["reply_to_message"] = {
            **_update(_REQUEST)["message"],
            "message_id": 20,
        }
        await bot.handle_event(Event.parse_event(retry))
        assert "不会重新执行待办" in sent[-1]["text"]
        await bot.handle_event(_event("第二次普通问题", message_id=23))
        await bot.handle_event(_event("/待办", message_id=24))
        assert sent[-1]["text"].count(_TITLE) == 1 and _OLD in sent[-1]["text"]
    finally:
        matcher.destroy()

    assert model_inputs == [_REQUEST, "第一次普通问题", _REQUEST, "第二次普通问题"]
    first, restarted = results
    (leaf,) = first[0]["result"]["tools"]
    assert (
        leaf["tool"] == "todos" and leaf["args"] == "action*: add; content*: 文本≤120"
    )
    assert first[1]["error_code"] == "invalid_args"
    assert first[2] == {"ok": True, "result": {"added": {"id": 2}}}
    assert first[3]["error_code"] == restarted[2]["error_code"] == "duplicate"


@pytest.mark.asyncio
async def test_todo_not_exposed_for_guessed_forwarded_media_or_disabled_agenda(
    pilot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media_turn import (
        TelegramMediaReply,
        TelegramPrivateMediaTurn,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.pilot_gate import (
        TelegramPrivatePilotSettings,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, _sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    checked = []

    async def prepared(*_: Any, **__: Any) -> TelegramMediaReply:
        return TelegramMediaReply(text=_REQUEST)

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        assert "todos" not in _leaves(tools)
        if messages[-1]["role"] != "tool":
            checked.append(
                next(m["content"] for m in reversed(messages) if m["role"] == "user")
            )
            return _proposal(_add("guess", _TITLE))
        return ChatCompletionMessage(role="assistant", content="没有添加")

    await build(complete).handle(bot, _event(), now=_NOW)
    monkeypatch.setattr(TelegramPrivateMediaTurn, "prepare", prepared)
    settings = TelegramPrivatePilotSettings(
        pilot_enabled=True,
        private_agent_enabled=True,
        private_agent_auto_reply=True,
        allowed_bot_users=frozenset({(bot.self_id, str(TELEGRAM_ID))}),
        media_enabled=True,
    )
    matcher = register_private_text_pilot(
        build(complete, settings=lambda: settings, agenda_root=tmp_path),
        clock=lambda: _NOW,
    )
    try:
        for text in (
            "怎么添加待办？",
            "不要帮我添加待办：周五交报告",
            "他让我添加待办：周五交报告",
        ):
            await bot.handle_event(_event(text))
        forwarded = _update(_REQUEST)
        forwarded["message"]["forward_origin"] = {
            "type": "hidden_user",
            "sender_user_name": "sample",
            "date": 1,
        }
        await bot.handle_event(Event.parse_event(forwarded))
        photo = _update(None)
        photo["message"]["caption"] = _REQUEST
        await bot.handle_event(Event.parse_event(photo))
    finally:
        matcher.destroy()
    assert checked.count(_REQUEST) == 3  # noqa: PLR2004 - root absent, forward, media
    assert not _has_records(tmp_path)


@pytest.mark.asyncio
async def test_rechecks_permission_immediately_before_inserting_todo(
    pilot: Any, tmp_path: Path
) -> None:
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    checks = 0
    proposed = False
    seen_errors = []

    async def guest(_actor: Any) -> bool:
        nonlocal checks
        if not proposed:
            return True
        checks += 1
        return checks == 1  # Initial batch check passes; exact write check does not.

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        nonlocal proposed
        if messages[-1]["role"] == "tool":
            seen_errors.append(json.loads(messages[-1]["content"])["error_code"])
            return ChatCompletionMessage(role="assistant", content="不得送出")
        assert "todos" in _leaves(tools)
        proposed = True
        return _proposal(_add("store", _TITLE))

    matcher = register_private_text_pilot(
        build(complete, agenda_root=tmp_path, guest_allowed=guest), clock=lambda: _NOW
    )
    try:
        await bot.handle_event(_event())
    finally:
        matcher.destroy()
    assert seen_errors == ["permission"]
    assert not sent and not _has_records(tmp_path)
