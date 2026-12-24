"""Shared group compaction and tool, isolated by verified Telegram receiver."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.bot import Bot as TelegramBot
from nonebot.adapters.telegram.config import BotConfig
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

_OTHER_BOT = -9
_DEPARTED_KEY = -12
_DEPARTED_ID = 302


@pytest.mark.asyncio
async def test_registered_group_memory_never_crosses_verified_bot_or_consent(  # noqa: PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.platform import runtime
    from src.plugins.yawn_core.webui.service import delete_one_memory
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import retention
    from src.plugins.yawn_core.yawn_agent.group import (
        dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.memory import compaction as memory
    from src.plugins.yawn_core.yawn_agent.memory.scope import (
        TelegramMemoryReceiver,
        receiver_cursor,
    )

    _, db, models, _ = capture_db
    adapter_type, bot = _bot()
    adapter = bot.adapter
    other = TelegramBot(adapter, "601", config=BotConfig(token="601:stub"))
    monkeypatch.setattr(runtime, "active_platforms", lambda: ["telegram"])
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())
    monkeypatch.setattr(adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(adapter, "_group_memory_compaction", True)
    monkeypatch.setattr(
        adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setattr(
        retention,
        "get_bots",
        lambda: {bot.self_id: bot, other.self_id: other},
    )
    monkeypatch.setattr(adapter, "_capture_target", (bot.self_id, GROUP_ID))
    for flag in (
        "TELEGRAM_GROUP_AGENT_DIALOGUE",
        "TELEGRAM_GROUP_AGENT_CONTEXT",
        "TELEGRAM_GROUP_AGENT_READ_TOOLS",
    ):
        monkeypatch.setenv(flag, "1")

    gone = {_DEPARTED_ID}
    verified_members = []

    async def request(setup: Request) -> Response:
        if setup.url.path.endswith("/getChatMember"):
            assert setup.json is not None and int(setup.json["chat_id"]) == GROUP_ID
            user_id = int(setup.json["user_id"])
            verified_members.append(user_id)
            data = _get_member_payload("left" if user_id in gone else "member", user_id)
        else:
            assert setup.url.path.endswith("/sendMessage")
            data = _group_update("已查询")["message"]
        return Response(200, content=json.dumps({"ok": True, "result": data}))

    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    now = memory.now_beijing()
    rows = models["GroupAgentMessage"]
    memory_row = models["AgentMemory"]
    db.add_all(
        [
            models["BotUser"](
                user_id=_OTHER_BOT, platform="telegram", platform_id="601"
            ),
            models["AgentPrivacy"](group_id=-8, user_id=-3, opted_out=True),
            models["BotUser"](
                user_id=_DEPARTED_KEY,
                platform="telegram",
                platform_id=str(_DEPARTED_ID),
            ),
            models["UserGroup"](group_id=-8, user_id=_DEPARTED_KEY, is_active=True),
            memory_row(
                group_id=-8,
                memory_key=f"daily:{now.date():%Y-%m-%d}",
                content="林场旧记忆不得跨 Bot",
                related_user_ids=[-5],
            ),
            rows(
                group_id=-8,
                bot_id=_OTHER_BOT,
                user_id=-5,
                message_id=11,
                received_at=now - timedelta(minutes=2),
                expires_at=now - timedelta(seconds=1),
                normalized_text="林场另一台 Bot 的活动记录，有独立计划和材料清单。",
            ),
            rows(
                group_id=-8,
                bot_id=-4,
                user_id=-3,
                message_id=12,
                received_at=now,
                normalized_text="林场已退出成员的消息不得被整理。",
            ),
            rows(
                group_id=-8,
                bot_id=-4,
                user_id=-5,
                message_id=13,
                received_at=now,
                normalized_text="林场图书角活动已经讨论通过，计划把书架移到北门入口。",
            ),
            rows(
                group_id=GROUP_ID,
                bot_id=-4,
                user_id=-5,
                message_id=14,
                received_at=now,
                normalized_text="林场其他群的内容亦不在授权范围。",
            ),
        ]
    )
    db.add(
        rows(
            group_id=-8,
            bot_id=-4,
            user_id=_DEPARTED_KEY,
            message_id=15,
            received_at=now,
            normalized_text="林场这位成员已离开，但本地名单还没同步。",
        )
    )
    await db.commit()

    async def summarize(payload: Any, **kwargs: Any) -> dict[str, str]:
        assert len(payload) == 1
        assert not kwargs["prior_summary"]
        assert not kwargs["known_facts"]
        text = payload[0]["text"]
        assert "已退出" not in text and "已离开" not in text
        assert "其他群" not in text
        return {"summary": text}

    model = AsyncMock(side_effect=summarize)
    monkeypatch.setattr(memory, "_model_summary", model)
    assert await memory.compact_group_memory(db, -8, now=now) == 3  # noqa: PLR2004
    scoped = TelegramMemoryReceiver(-8, -4, int(bot.self_id), GROUP_ID)
    assert _DEPARTED_ID in verified_members
    (other_message,) = (
        await db.scalars(select(rows).where(rows.bot_id == _OTHER_BOT))
    ).all()
    assert (await receiver_cursor(db, scoped)).row_id > other_message.id
    monkeypatch.setattr(adapter, "_capture_target", (other.self_id, GROUP_ID))
    assert await memory.compact_group_memory(db, -8, now=now) == 1
    assert model.await_count == 2  # noqa: PLR2004
    monkeypatch.setattr(adapter, "_capture_target", (bot.self_id, GROUP_ID))
    assert await memory.compact_group_memory(db, -8, now=now) == 0

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    tool_results: list[dict[str, Any]] = []
    initial: list[str] = []

    async def complete(
        messages: Any, tools: Any, **_kwargs: Any
    ) -> LLMToolCompletionResult:
        received = [
            json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"
        ]
        if received:
            tool_results.extend(received)
            reply = ChatCompletionMessage(role="assistant", content="已查询")
        else:
            initial.append(str(messages))
            names = {tool["function"]["name"] for tool in tools}
            assert {"get_recent_group_messages", "search_group_memory"} <= names
            assert (
                "remember_about_me" not in names and "list_user_relations" not in names
            )
            if any(
                "撤权" in msg.get("content", "")
                for msg in messages
                if msg["role"] == "user"
            ):
                monkeypatch.setattr(adapter, "_group_memory_compaction", False)
            reply = _proposal(_call("memory", "search_group_memory", {"query": "林场"}))
        return LLMToolCompletionResult(reply, "stop", None, None, None, None, "ok", 0)

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)

    async def dispatch(text: str, message_id: int) -> None:
        raw = _group_update(f"小助手，{text}")
        raw["message"]["message_id"] = message_id
        await bot.handle_event(Event.parse_event(raw))

    await dispatch("查林场约定", 50)
    assert "group_summary" in initial[0] and "北门" in initial[0]
    assert all(
        term not in initial[0] for term in ("林场旧记忆", "另一台 Bot", "已离开")
    )
    assert len(tool_results[0]["result"]) == 1
    cursor_id = await db.scalar(
        select(memory_row.id).where(
            memory_row.scope == scoped.memory_scope, memory_row.visibility == "internal"
        )
    )
    assert cursor_id is not None
    assert await delete_one_memory(db, -8, cursor_id) == 0
    assert "北门" in str(tool_results[0])
    assert all(
        term not in str(tool_results[0]) for term in ("另一台", "旧记忆", "内部游标")
    )

    # Retained summary from an otherwise eligible former member must not return,
    # even if the truncated evidence contains only current participants.
    (summary,) = (
        await db.scalars(select(memory_row).where(*scoped.summary_clauses))
    ).all()
    summary.related_user_ids = [-5, -3]
    await db.commit()
    await dispatch("再查林场", 51)
    assert tool_results[1]["result"] == []
    summary.related_user_ids = [-5, _DEPARTED_KEY]
    await db.commit()
    verified_members.clear()
    await dispatch("核对实际群成员", 52)
    assert tool_results[2]["result"] == []
    assert _DEPARTED_ID in verified_members

    gone.add(TELEGRAM_ID)
    await dispatch("请求者已经离群", 53)
    assert tool_results[3]["error_code"] == "permission"
    gone.remove(TELEGRAM_ID)
    await dispatch("查询时撤权", 54)
    assert tool_results[4]["error_code"] == "permission"
