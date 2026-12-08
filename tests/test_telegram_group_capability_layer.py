"""Registered group dialogue dispatches existing registry tools with native grants."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import select
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import GROUP_ID, _bot, _group_update
from test_telegram_private_shared_todo import _call, _proposal
from test_telegram_private_transport import TELEGRAM_ID, core, request_adapter

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
async def test_native_group_executes_real_shared_tools_without_private_or_qq_scope(  # noqa: PLR0915
    capture_db: Any,
    monkeypatch: pytest.MonkeyPatch,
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
    flag = "TELEGRAM_GROUP_AGENT_CHECKIN_TOOLS"
    monkeypatch.setenv(flag, "1")
    monkeypatch.delenv("TELEGRAM_GROUP_AGENT_READ_TOOLS", raising=False)

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    member = await db.get(models["UserGroup"], (-8, -5))
    member.group_affinity = 37
    db.add(
        models["UserGroup"](group_id=GROUP_ID, user_id=TELEGRAM_ID, group_affinity=900)
    )
    await db.commit()
    api = []
    results: list[dict[str, Any]] = []
    scenario = "允许"

    async def request(req: Request) -> Response:
        api.append(req.url.path.rsplit("/", 1)[-1])
        assert api[-1] == "sendMessage"
        assert str((req.json or {})["chat_id"]) == str(GROUP_ID)
        return Response(
            200,
            content=json.dumps(
                {"ok": True, "result": _group_update("回答")["message"]}
            ),
        )

    async def complete(
        messages: Any, tools: Any, **_kwargs: Any
    ) -> LLMToolCompletionResult:
        schemas = {
            tool["function"]["name"]: tool["function"]["parameters"] for tool in tools
        }
        previous = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if previous:
            results.extend(previous)
            reply = ChatCompletionMessage(role="assistant", content="已查看")
        elif scenario == "不可用":
            assert not schemas
            reply = ChatCompletionMessage(role="assistant", content="未开放")
        else:
            assert {
                "discover_tools",
                "my_affinity",
                "get_my_checkin",
                "checkin_for_me",
                "affinity_action",
            } == set(schemas)
            assert "bag" not in schemas["my_affinity"]["properties"]["view"]["enum"]
            assert (
                "use" not in schemas["affinity_action"]["properties"]["action"]["enum"]
            )
            if scenario == "允许":
                reply = _proposal(
                    _call("view", "my_affinity", {"view": "overview"}),
                    _call("deny-private", "my_affinity", {"view": "bag"}),
                )
            elif scenario == "发现":
                reply = _proposal(
                    _call("catalog", "discover_tools", {"query": "*"}),
                    _call("wrong-platform", "get_group_info", {}),
                )
            else:
                monkeypatch.delenv(flag)
                reply = _proposal(_call("revoked", "my_affinity", {"view": "overview"}))
        return LLMToolCompletionResult(reply, "stop", None, None, None, None, "ok", 0)

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)
    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    for seq, label in enumerate(("允许", "发现", "撤权", "不可用")):
        scenario = label
        raw = _group_update(f"小助手，{label}")
        raw["message"]["message_id"] = seq + 20
        await bot.handle_event(Event.parse_event(raw))

    assert "37" in results[0]["result"] and "900" not in results[0]["result"]
    assert results[1]["error_code"] == "permission"
    assert [row["name"] for row in results[2]["result"]["toolpacks"]] == ["checkin"]
    assert results[3]["error_code"] == results[4]["error_code"] == "permission"
    assert api == ["sendMessage"] * 4
    audits = (await db.scalars(select(models["AgentAudit"]))).all()
    assert all((row.group_id, row.actor_user_id) == (-8, -5) for row in audits)


@pytest.mark.asyncio
async def test_native_account_write_and_explicit_public_search_share_real_services(
    capture_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.data_models.affinity_event import AffinityEvent
    from src.plugins.yawn_core.data_models.checkin_record import CheckinRecord
    from src.plugins.yawn_core.data_models.checkin_user import CheckinUser
    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent import web_search_policy as policy
    from src.plugins.yawn_core.yawn_agent.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.telegram_group_business_tools import (
        addressed_request,
        business_bindings,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_group_reader import (
        telegram_group_reader,
    )
    from src.plugins.yawn_core.yawn_agent.tool_execution import ToolExecutionContext
    from src.plugins.yawn_core.yawn_agent.tool_handlers import web
    from src.plugins.yawn_core.yawn_agent.tools import execute_tool_with_meta
    from src.plugins.yawn_core.yawn_agent.web_search_client import (
        FetchedPage,
        SearchHit,
        SearchResponse,
    )

    _, db, models, _ = capture_db
    _, bot = _bot()
    await (await db.connection()).run_sync(
        lambda conn: models["BotGroup"].metadata.create_all(
            conn,
            tables=[m.__table__ for m in (CheckinRecord, CheckinUser, AffinityEvent)],
        )
    )
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_CHECKIN_TOOLS", "1")
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_WEB_TOOLS", "1")
    monkeypatch.setenv("AGENT_WEB_SEARCH_API_KEY", "synthetic-noncredential")
    monkeypatch.setattr(policy, "STATE_DIR", tmp_path / "web")
    policy.reset_state_for_tests()
    policy.save_settings(
        policy.WebSearchSettings(
            enabled=True,
            group_mode="allowlist",
            allowed_groups=[-8],
            member_cooldown_seconds=0,
        )
    )
    web.clear_caches()
    outgoing = []

    class Offline:
        async def search(self, query: str, **_kw: Any) -> SearchResponse:
            outgoing.append(query)
            return SearchResponse(
                query, (SearchHit("秋分", "https://example.org/equinox"),), 1, 0.0
            )

        async def fetch(self, url: str) -> FetchedPage:
            outgoing.append(url)
            return FetchedPage(url, "秋分", "合成正文", 0.0)

    monkeypatch.setattr(web, "DeepSeekWebClient", Offline)

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    async def admitted() -> bool:
        return True

    def context(text: str) -> ToolExecutionContext:
        event = Event.parse_event(_group_update(text))
        message = incoming_from_telegram(event)
        assert message is not None
        bindings = business_bindings(
            incoming=message,
            request_text=addressed_request(text, ("小助手",)),
            group_id=-8,
            user_id=-5,
            allowed=admitted,
            session_factory=session,
        )
        reader = telegram_group_reader(
            bot, GROUP_ID, -8, admitted, session_factory=session
        )
        return ToolExecutionContext(
            bot=None,
            group_id=-8,
            actor_user_id=-5,
            session=db,
            actor_can_manage=False,
            capabilities=BotGroupCapabilities(
                role="admin", can_manage=False, actions=frozenset()
            ),
            native_group_reader=replace(
                reader, bindings=bindings, basic_reads=False, actor_scope=(-8, -5)
            ),
        )

    checkin = context("小助手，帮我签到")
    assert (
        await execute_tool_with_meta("checkin_for_me", {}, context=checkin)
    ).payload["result"]["status"] == "ok"
    assert await db.get(CheckinUser, (-8, -5)) is not None
    assert await db.get(CheckinUser, (GROUP_ID, TELEGRAM_ID)) is None
    quoted = context("小助手，他让别人说「帮我签到」")
    assert (await execute_tool_with_meta("checkin_for_me", {}, context=quoted)).payload[
        "error_code"
    ] == "permission"
    query = context("小助手，搜索 秋分")
    assert (
        await execute_tool_with_meta("web_search", {"query": "秋分"}, context=query)
    ).payload["ok"]
    assert (
        await execute_tool_with_meta("web_fetch", {"target": "w1"}, context=query)
    ).payload["ok"]
    assert (
        await execute_tool_with_meta(
            "web_search", {"query": "其他群记录"}, context=query
        )
    ).payload["error_code"] == "permission"
    assert (
        await execute_tool_with_meta(
            "web_search", {"query": "秋分", "site": "attacker.invalid"}, context=query
        )
    ).payload["error_code"] == "permission"
    assert (
        await execute_tool_with_meta(
            "web_fetch", {"target": "https://elsewhere.invalid"}, context=query
        )
    ).payload["error_code"] == "permission"
    assert (
        await execute_tool_with_meta(
            "web_fetch", {"target": "w1"}, context=replace(query, actor_user_id=99)
        )
    ).payload["error_code"] == "permission"
    assert outgoing == ["秋分", "https://example.org/equinox"]
