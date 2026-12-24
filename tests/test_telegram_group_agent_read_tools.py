"""Registered native group tools keep shared schemas, execution and audit."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
async def test_group_agent_uses_only_registered_scoped_read_tools(  # noqa: C901, PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.group import dialogue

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
    context_flag = "TELEGRAM_GROUP_AGENT_CONTEXT"
    monkeypatch.delenv(context_flag, raising=False)
    history_tool = "get_recent_group_messages"
    flag = "TELEGRAM_GROUP_AGENT_READ_TOOLS"
    monkeypatch.delenv(flag, raising=False)

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    api: list[str] = []
    results: list[dict[str, Any]] = []
    requester_admin = False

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
        elif method == "getChatAdministrators":
            result = [
                _get_member_payload("creator", TELEGRAM_ID),
                _get_member_payload("creator", 987654),
                {**_get_member_payload("creator", TELEGRAM_ID), "is_anonymous": True},
            ]
        elif method == "getChatMember":
            target = int(data["user_id"])
            assert target in {TELEGRAM_ID, 301}
            is_owner = target == TELEGRAM_ID and requester_admin
            status = "creator" if is_owner else "member"
            result = _get_member_payload(status, target)
        else:
            assert method == "sendMessage"
            result = _group_update("已查询")["message"]
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    async def complete(  # noqa: C901, PLR0912 - configured tool scenarios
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
        elif "查历史" in user:
            assert names == {
                "get_group_info",
                "get_group_member",
                history_tool,
                "get_message",
            }
            reply = _proposal(
                _call("history", history_tool, {"keyword": "脉冲"}),
                _call("my", history_tool, {"user_id": TELEGRAM_ID, "count": 1}),
            )
        elif "按编号" in user:
            reply = _proposal(
                _call("exact", "get_message", {"message_id": 2}),
                _call("other", "get_message", {"message_id": 4}),
            )
        elif "撤掉上下文" in user:
            assert history_tool in names
            monkeypatch.delenv(context_flag)
            reply = _proposal(_call("history-denied", history_tool, {}))
        elif "撤掉权限" in user:
            assert names == {"get_group_info", "get_group_member"}
            monkeypatch.delenv(flag)
            reply = _proposal(_call("deny", "get_group_info", {}))
        elif "管理员有谁" in user:
            assert "list_group_admins" in names
            assert "list_group_members" not in names
            reply = _proposal(_call("admins", "list_group_admins", {}))
        elif "查找成员" in user:
            assert "find_group_member" in names
            assert "list_group_members" not in names
            reply = _proposal(
                _call("explicit", "find_group_member", {"query": "Alice"}),
                _call("different", "find_group_member", {"query": "Bob"}),
            )
        elif "本群成员列表" in user:
            if requester_admin:
                assert "list_group_members" in names
                reply = _proposal(_call("roster", "list_group_members", {}))
            else:
                assert "list_group_members" not in names
                reply = ChatCompletionMessage(role="assistant", content="未开放列表")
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

    # The stored-message reader must use the same receiver, member and retention
    # scope as prompt history. Native user IDs (not negative DB keys) filter it.
    monkeypatch.setenv(flag, "1")
    monkeypatch.setenv(context_flag, "1")
    now = now_beijing()
    base = {"bot_id": -4, "group_id": -8, "user_id": -5, "received_at": now}
    db.add_all(
        [
            models["GroupAgentMessage"](
                **(base | overrides), message_id=mid, normalized_text=text
            )
            for mid, text, overrides in (
                (2, "脉冲 B", {}),
                (1, "脉冲 A", {}),
                (3, "脉冲 其他机器人", {"bot_id": -7}),
                (4, "脉冲 其他群", {"group_id": GROUP_ID}),
                (5, "脉冲 已退出", {"user_id": -3}),
                (6, "脉冲 带附件", {"media_refs": [{"file_id": "opaque"}]}),
                (7, "脉冲 已转发", {"forward_tree": [{"user_id": -5}]}),
                (8, "脉冲 已过期", {"expires_at": now - timedelta(days=1)}),
                (9, "脉冲 QQ", {"user_id": TELEGRAM_ID}),
                (24, "脉冲 当前消息", {}),
                (1000, "脉冲 未来", {}),
            )
        ]
    )
    db.add(models["AgentPrivacy"](group_id=-8, user_id=-3, opted_out=True))
    await db.commit()
    await dispatch("查历史", 24)
    assert results[5]["result"] == {
        "count": 2,
        "items": [
            {
                "message_id": i,
                "user_id": TELEGRAM_ID,
                "name": str(TELEGRAM_ID),
                "text": text,
            }
            for i, text in ((1, "脉冲 A"), (2, "脉冲 B"))
        ],
    }
    assert results[6]["result"] == {
        "count": 1,
        "items": results[5]["result"]["items"][-1:],
    }
    await dispatch("按编号", 25)
    assert results[7]["result"]["text"] == "脉冲 B"
    assert results[8]["error_code"] == "not_found"
    await dispatch("撤掉上下文", 26)
    assert results[9]["error_code"] == "permission"
    assert api[-2:] == ["sendMessage", "sendMessage"]

    await dispatch("管理员有谁", 27)
    assert api[-2:] == ["getChatAdministrators", "sendMessage"]
    assert results[10]["result"] == {
        "items": [{"user_id": TELEGRAM_ID, "name": "Alice", "role": "owner"}],
        "count": 1,
    }

    candidate = await db.get(models["UserGroup"], (-8, -3))
    privacy = await db.get(models["AgentPrivacy"], (-8, -3))
    assert candidate is not None and privacy is not None
    candidate.group_nickname = "Alice"
    before = api.count("getChatMember")
    await db.commit()
    await dispatch("查找成员：Alice", 28)
    assert api.count("getChatMember") == before
    assert results[11]["result"]["items"] == []
    assert results[12]["error_code"] == "permission"
    privacy.opted_out = False
    await db.commit()
    await dispatch("查找成员：Alice", 29)
    assert api.count("getChatMember") == before + 1
    assert results[13]["result"]["items"] == [
        {"user_id": 301, "name": "Alice", "exact": True}
    ]

    await dispatch("查看本群成员列表", 30)
    requester_admin = True
    privacy.opted_out = True
    await db.commit()
    await dispatch("查看本群成员列表", 31)
    assert results[-1]["result"]["items"] == [{"name": "Alice", "role": "owner"}]
    assert results[-1]["result"]["complete"] is False
    privacy.opted_out = False
    await db.commit()
    await dispatch("查看本群成员列表", 32)
    assert results[-1]["result"]["count"] == 2  # noqa: PLR2004
    assert all("user_id" not in item for item in results[-1]["result"]["items"])

    rows = (await db.scalars(select(models["AgentAudit"]))).all()
    assert all((row.group_id, row.actor_user_id) == (-8, -5) for row in rows)
    assert [row.tool_name for row in rows if row.result == "success"] == [
        "get_group_info",
        "get_group_member",
        history_tool,
        history_tool,
        "get_message",
        "list_group_admins",
        "find_group_member",
        "find_group_member",
        "list_group_members",
        "list_group_members",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ("revoked_during_lookup", "anonymous", "bot"))
async def test_member_reader_returns_no_identity_after_consent_or_privacy_changes(
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.reader import (
        telegram_group_reader,
    )

    _, db, models, _ = capture_db
    adapter_type, bot = _bot()
    target = 301  # Different from the requesting user.
    api_calls: list[str] = []

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    async def allowed() -> bool:
        return True

    async def request(setup: Request) -> Response:
        name = setup.url.path.rsplit("/", 1)[-1]
        assert name == "getChatMember" and setup.json is not None
        assert str(setup.json["chat_id"]) == str(GROUP_ID)
        assert str(setup.json["user_id"]) == str(target)
        api_calls.append(name)
        status = "creator" if case == "anonymous" else "member"
        payload = _get_member_payload(status, target)
        if case == "revoked_during_lookup":
            db.add(models["AgentPrivacy"](group_id=-8, user_id=-3, opted_out=True))
            await db.commit()
        elif case == "anonymous":
            payload["is_anonymous"] = True
        else:
            payload["user"]["is_bot"] = True
        return Response(200, content=json.dumps({"ok": True, "result": payload}))

    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    reader = telegram_group_reader(bot, GROUP_ID, -8, allowed, session_factory=session)
    with pytest.raises(PermissionError):
        await reader.group_member(target)
    assert api_calls == ["getChatMember"]
    if case == "revoked_during_lookup":
        with pytest.raises(PermissionError):
            await reader.group_member(target)
        assert api_calls == ["getChatMember"]


@pytest.mark.asyncio
async def test_qq_and_telegram_group_info_share_the_real_tool_projection(
    capture_db: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.reader import (
        telegram_group_reader,
    )
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext
    from src.plugins.yawn_core.yawn_agent.tools.handlers import history

    _, db, _, _ = capture_db
    adapter_type, tg = _bot()
    qq_id = 24680
    title, member_count, capacity = "同一场景", 19, 200
    capabilities = BotGroupCapabilities(
        role="admin", can_manage=True, actions=frozenset({"get_group_info"}),
    )
    qq_call = AsyncMock(return_value={
        "group_id": qq_id, "group_name": title, "member_count": member_count,
        "max_member_count": capacity, "invite_link": "not-for-agent",
    })
    qq = SimpleNamespace(call_api=qq_call)
    monkeypatch.setattr(history, "probe_group_capabilities", AsyncMock(
        return_value=capabilities,
    ))

    async def api(request: Request) -> Response:
        assert str(request.json["chat_id"]) == str(GROUP_ID)
        if request.url.path.endswith("/getChat"):
            value: Any = {
                "id": GROUP_ID, "type": "supergroup", "title": title,
                "accent_color_id": 0, "max_reaction_count": 1,
                "invite_link": "not-for-agent",
            }
        else:
            assert request.url.path.endswith("/getChatMemberCount")
            value = member_count
        return Response(200, content=json.dumps({"ok": True, "result": value}))

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(adapter_type, "request", request_adapter(api))
    allowed = AsyncMock(return_value=True)
    native = telegram_group_reader(tg, GROUP_ID, -8, allowed, session_factory=session)
    qq_result = await history.handle(
        "get_group_info", {}, ToolExecutionContext(qq, qq_id, 12, db, capabilities),
    )
    tg_context = ToolExecutionContext(
        tg, -8, -5, db, capabilities, native_group_reader=native,
    )
    tg_result = await history.handle("get_group_info", {}, tg_context)
    common = {"group_name": title, "member_count": member_count, "bot_role": "admin"}
    assert qq_result.result == {
        **common, "group_id": qq_id, "max_member_count": capacity,
    }
    assert tg_result.result == {**common, "group_id": GROUP_ID}
    qq_call.assert_awaited_once_with("get_group_info", group_id=qq_id)
    allowed.return_value = False
    with pytest.raises(PermissionError, match="资料查询已关闭"):
        await history.handle("get_group_info", {}, tg_context)
