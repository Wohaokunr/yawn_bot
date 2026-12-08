"""Registered native group tools keep shared schemas, execution and audit."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import select
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import (
    GROUP_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_shared_todo import _call, _proposal
from test_telegram_private_transport import TELEGRAM_ID, core, request_adapter

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
async def test_group_agent_uses_only_registered_scoped_read_tools(  # noqa: C901, PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent import dialogue, telegram_group_dialogue

    _, db, models, _ = capture_db
    adapter_type, bot = _bot()
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    flag = "TELEGRAM_GROUP_AGENT_READ_TOOLS"
    monkeypatch.delenv(flag, raising=False)

    @asynccontextmanager
    async def session() -> Any:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    api: list[str] = []
    results: list[dict[str, Any]] = []

    async def request(setup: Request) -> Response:
        method = setup.url.path.rsplit("/", 1)[-1]
        data = setup.json
        assert data is not None and str(data["chat_id"]) == str(GROUP_ID)
        api.append(method)
        if method == "getChat":
            result: Any = {
                "id": GROUP_ID,
                "type": "supergroup",
                "title": "合成群聊",
                "accent_color_id": 0,
                "max_reaction_count": 1,
                "invite_link": "出站不得返回的邀请链接",
            }
        elif method == "getChatMemberCount":
            result = 12
        elif method == "getChatMember":
            assert str(data["user_id"]) == str(TELEGRAM_ID)
            result = _get_member_payload("member", TELEGRAM_ID)
        else:
            assert method == "sendMessage"
            result = _group_update("已查询")["message"]
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    async def complete(
        messages: Any, tools: Any, **_kwargs: Any
    ) -> LLMToolCompletionResult:
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        names = {t["function"]["name"] for t in tools}
        received = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if received:
            results.extend(received)
            reply = ChatCompletionMessage(role="assistant", content="已查询")
        elif "默认关闭" in user:
            assert not names
            reply = ChatCompletionMessage(role="assistant", content="工具未开")
        elif "撤掉权限" in user:
            assert names == {"get_group_info", "get_group_member"}
            monkeypatch.delenv(flag)
            reply = _proposal(_call("deny", "get_group_info", {}))
        elif "查询现有成员" in user:
            reply = _proposal(
                _call("member", "get_group_member", {"user_id": TELEGRAM_ID}),
                _call("other", "get_group_member", {"user_id": 987654}),
            )
        else:
            assert names == {"get_group_info", "get_group_member"}
            reply = _proposal(
                _call("group", "get_group_info", {}),
                _call("overreach", "discover_tools", {"family": "group"}),
            )
        return LLMToolCompletionResult(reply, "stop", None, None, None, None, "ok", 0)

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)
    monkeypatch.setattr(adapter_type, "request", request_adapter(request))

    async def dispatch(text: str, message_id: int) -> None:
        raw = _group_update(f"小助手，{text}")
        raw["message"]["message_id"] = message_id
        await bot.handle_event(Event.parse_event(raw))

    await dispatch("默认关闭", 20)
    assert api == ["sendMessage"]

    monkeypatch.setenv(flag, "1")
    await dispatch("查群人数", 21)
    assert api == ["sendMessage", "getChat", "getChatMemberCount", "sendMessage"]
    assert results[0]["result"]["member_count"] == 12  # noqa: PLR2004
    assert "邀请链接" not in str(results)
    assert results[1]["error_code"] == "permission"
    await dispatch("查询现有成员", 22)
    assert api[-2:] == ["getChatMember", "sendMessage"]
    assert results[2]["result"]["name"] == "Alice"
    assert results[3]["error_code"] == "permission"
    await dispatch("撤掉权限", 23)
    assert results[4]["error_code"] == "permission"
    assert api[-3:] == ["getChatMember", "sendMessage", "sendMessage"]

    rows = (await db.scalars(select(models["AgentAudit"]))).all()
    assert all((row.group_id, row.actor_user_id) == (-8, -5) for row in rows)
    assert [row.tool_name for row in rows if row.result == "success"] == [
        "get_group_info",
        "get_group_member",
    ]
