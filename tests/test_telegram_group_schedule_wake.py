"""One leased task via shared QQ scheduling, native Telegram transport, offline."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_telegram_group_agent_read_tools import _call, _proposal
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import (
    GROUP_ID,
    TELEGRAM_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_transport import core

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", [
        "delivered", "privacy_revoked", "wrong_bot", "unknown_receipt", "edited",
        "switch_off", "creator_left", "history", "context_revoked", "foreground_only",
        "read_ok", "read_revoked", "read_disabled", "read_ignored",
        "read_not_confirmed", "web_ok", "web_revoked", "web_no_grant",
        "admins_ok", "admins_revoked", "admins_no_grant",
        "fetch_ok", "fetch_revoked", "fetch_no_grant", "fetch_invalid",
    ],
)
async def test_original_due_runner_dispatches_only_to_bound_telegram_group(  # noqa: C901, PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, mode: str, tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.data_models.agent_scheduled_task import (
        AgentScheduledTask,
    )
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent import (
        dialogue,
        telegram_group_context,
        web_search_client,
        web_search_policy,
    )
    from src.plugins.yawn_core.yawn_agent import (
        schedule_runner as runner,
    )
    from src.plugins.yawn_core.yawn_agent import (
        schedule_store as store,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_group_schedule_wake as native,
    )
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.tool_handlers import web
    from src.plugins.yawn_core.yawn_agent.web_search_output import TtlCache

    capture, db, models, _ = capture_db
    conn = await db.connection()
    await conn.run_sync(
        lambda sync: AgentScheduledTask.metadata.create_all(
            sync, tables=[AgentScheduledTask.__table__],
        ),
    )
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc).replace(tzinfo=None)
    settings = ScheduleSettings()
    _, bot = _bot()
    adapter = bot.adapter
    member_count = 12
    calls: list[str] = []
    observed: list[str] = []

    factory = async_sessionmaker(db.bind, expire_on_commit=False)

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        async with factory() as isolated:
            yield isolated

    def reject_qq_bot_lookup() -> Any:
        pytest.fail("Telegram wake must never select a QQ bot")

    monkeypatch.setattr(runner, "get_session", session)
    monkeypatch.setattr(runner, "get_bots", reject_qq_bot_lookup)
    monkeypatch.setattr(runner, "now_beijing", lambda: now + timedelta(minutes=2))
    monkeypatch.setattr(runner, "load_settings", lambda: settings)
    monkeypatch.setattr(runner, "group_runs_today", lambda _group: 0)
    monkeypatch.setattr(runner, "record_run_usage", lambda *_args, **_kw: None)
    monkeypatch.setattr(native, "get_bots", lambda: {bot.self_id: bot})
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv(
        native.TELEGRAM_GROUP_SCHEDULE_SWITCH, "0" if mode == "switch_off" else "1"
    )
    monkeypatch.setattr(adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        adapter, "startup_self_check", lambda _sid: ("disabled", "admin"),
    )

    history = mode in {"history", "context_revoked"}
    wants_read = mode.startswith("read_")
    wants_fetch = mode.startswith("fetch_")
    wants_web = mode.startswith("web_") or wants_fetch
    tool = native.WEB_FETCH_TOOL if wants_fetch else native.WEB_SEARCH_TOOL
    field = "target" if wants_fetch else "query"
    can_send_web = mode in {"web_ok", "fetch_ok"}
    ran_web = can_send_web or mode in {"web_revoked", "fetch_revoked"}
    wants_admins = mode.startswith("admins_")
    query = "Python 3.10 发布说明"
    url = "https://example.com/reading"
    target = "w1" if mode == "fetch_invalid" else (url if wants_fetch else query)
    content = "离线网页正文" if wants_fetch else "离线搜索摘要"
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_WEB_TOOLS", "1")
    monkeypatch.setenv("AGENT_WEB_SEARCH_API_KEY", "offline")
    monkeypatch.setattr(web_search_policy, "STATE_DIR", tmp_path / "web")
    monkeypatch.setattr(web, "_search_cache", TtlCache())
    monkeypatch.setattr(web, "_fetch_cache", TtlCache())

    async def search(term: str, *, count: int, need_content: bool) -> Any:
        assert term == query and count > 0 and not need_content
        if mode == "web_revoked":
            monkeypatch.setenv(native.TELEGRAM_GROUP_SCHEDULE_READ, "0")
        hit = web_search_client.SearchHit(
            "发布", "https://example.com/", "离线搜索摘要",
        )
        return web_search_client.SearchResponse(term, (hit,), 1, 0)

    async def fetch(value: str) -> Any:
        assert value == url
        if mode == "fetch_revoked":
            monkeypatch.setenv(native.TELEGRAM_GROUP_SCHEDULE_READ, "0")
        return web_search_client.FetchedPage(url, "读书资料", content, 0)

    provider = AsyncMock(side_effect=fetch if wants_fetch else search)
    monkeypatch.setattr(web, "DeepSeekWebClient", lambda: SimpleNamespace(**{
        "fetch" if wants_fetch else "search": provider,
    }))
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_READ_TOOLS", "1")
    monkeypatch.setenv(
        native.TELEGRAM_GROUP_SCHEDULE_READ, "0" if mode == "read_disabled" else "1",
    )
    monkeypatch.setenv(
        "TELEGRAM_GROUP_AGENT_CONTEXT", "1" if mode != "delivered" else "0",
    )
    monkeypatch.setenv(native.TELEGRAM_GROUP_SCHEDULE_CONTEXT, "1" if history else "0")
    assert await capture(_group_update("same-scope-reading-club-chapter")) == "stored"
    captured = (await db.scalars(select(models["GroupAgentMessage"]))).one()
    for msg_id, (group, bot_key, user, text) in enumerate([
        (GROUP_ID, -4, -5, "other-room-secret"),
        (-8, 600, -5, "other-bot-secret"),
        (-8, -4, -3, "member-opted-out-secret"),
        (-8, -4, TELEGRAM_ID, "qq-author-secret"),
    ], start=100):
        db.add(models["GroupAgentMessage"](
            group_id=group, bot_id=bot_key, user_id=user,
            message_id=msg_id, normalized_text=text, received_at=captured.received_at,
        ))
    db.add(models["AgentPrivacy"](group_id=-8, user_id=-3, opted_out=True))
    await db.commit()

    async def read_context(*args: Any, **kwargs: Any) -> Any:
        assert history, "must not read context without the room grant"
        return await native_context(*args, **kwargs)

    native_context = telegram_group_context.telegram_group_text_context
    monkeypatch.setattr(
        telegram_group_context, "telegram_group_text_context", read_context,
    )

    # Native 600 also exists as a QQ number. The runner must use the mapped row.
    db.add(models["BotUser"](user_id=int(bot.self_id)))
    read_prefix = ""
    if wants_read:
        read_prefix = "用[get_group_info] "
    elif wants_admins:
        read_prefix = "用[list_group_admins] "
    row, reused, _ = await store.create_task(
        db,
        group_id=-8, bot_id=int(bot.self_id) if mode == "wrong_bot" else -4,
        creator_user_id=-5, creator_name="Alice", settings=settings, now=now,
        source_kind=runner.TELEGRAM_AGENT_SOURCE,
        draft=store.TaskDraft(
            instruction=(
                f"用[{tool}] {target}" if wants_web else
                f"{read_prefix}到点给本群读书提示"
            ),
            schedule={"kind": "once", "delay_minutes": 2},
            mode="agent", mention_creator=False,
        ),
    )
    assert not reused
    if wants_read and mode != "read_not_confirmed":
        row.schedule = {
            **row.schedule, native.NATIVE_READ_GRANT: native.GROUP_INFO_TOOL,
        }
    if wants_web and mode not in {"web_no_grant", "fetch_no_grant"}:
        row.schedule = {
            **row.schedule, native.NATIVE_READ_GRANT: tool,
        }
    if wants_admins and mode != "admins_no_grant":
        row.schedule = {
            **row.schedule, native.NATIVE_READ_GRANT: native.GROUP_ADMINS_TOOL,
        }
    row.last_output = "prior-run-do-not-replay"
    await db.commit()

    async def request(setup: Request) -> Response:
        endpoint = setup.url.path.rsplit("/", 1)[-1]
        calls.append(endpoint)
        payload = setup.json
        assert payload is not None and payload["chat_id"] == str(GROUP_ID)
        if endpoint == "getChatMember":
            assert payload["user_id"] == str(TELEGRAM_ID)
            role = "left" if mode == "creator_left" else "creator"
            result = _get_member_payload(role, TELEGRAM_ID)
        elif endpoint == "getChat":
            assert mode in {"read_ok", "read_revoked"}
            result = {
                "id": GROUP_ID, "type": "supergroup", "title": "读书群",
                "accent_color_id": 0, "max_reaction_count": 1,
                "invite_link": "this-invite-must-not-appear",
            }
        elif endpoint == "getChatAdministrators":
            assert wants_admins
            result = [
                _get_member_payload("creator", TELEGRAM_ID),
                _get_member_payload("creator", 987654),
                {**_get_member_payload("creator", 987655), "is_anonymous": True},
            ]
        elif endpoint == "getChatMemberCount":
            assert mode in {"read_ok", "read_revoked"}
            result = member_count
        else:
            assert endpoint == "sendMessage"
            assert payload["text"] == "本次读第 4 章"
            result = _group_update(payload["text"])["message"]
            result["from"] = {
                "id": int(bot.self_id), "is_bot": True, "first_name": "Bot",
            }
            if mode == "unknown_receipt":
                result["message_id"] = 0
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    async def complete(  # noqa: C901, PLR0912, PLR0915 - independent cases
        messages: Any, tools: Any, **_kw: Any,
    ) -> Any:
        if wants_web:
            assert {t["function"]["name"] for t in tools} == {tool}
            props = tools[0]["function"]["parameters"]["properties"]
            assert set(props) == {field} and props[field]["enum"] == [target]
        elif wants_read:
            assert {tool["function"]["name"] for tool in tools} == {"get_group_info"}
        elif wants_admins:
            assert {tool["function"]["name"] for tool in tools} == {"list_group_admins"}
        else:
            assert not tools
        text = str(messages)
        assert "本轮不是有人刚发消息" in text
        assert (target if wants_web else "到点给本群读书提示") in text
        assert ("same-scope-reading-club-chapter" in text) == history
        assert "-secret" not in text and "prior-run-do-not-replay" not in text
        if mode == "context_revoked":
            monkeypatch.setenv(native.TELEGRAM_GROUP_SCHEDULE_CONTEXT, "0")
        observed.append(text)
        reply = ChatCompletionMessage(role="assistant", content="本次读第 4 章")
        if mode in {"read_ok", "read_revoked"}:
            tool_rows = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if tool_rows:
                assert tool_rows[0]["result"]["member_count"] == member_count
                assert tool_rows[1].get("ok") is False or "error" in tool_rows[1]
                assert "this-invite" not in str(tool_rows)
                if mode == "read_revoked":
                    monkeypatch.setenv(native.TELEGRAM_GROUP_SCHEDULE_READ, "0")
            else:
                reply = _proposal(
                    _call("info", "get_group_info", {}),
                    _call("deny", "get_group_member", {"user_id": TELEGRAM_ID}),
                )
        if wants_admins:
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                reply = _proposal(
                    _call("blocked", "get_group_info", {}),
                    _call("admins", "list_group_admins", {}),
                )
            else:
                admins = results[-1]["result"]
                assert [admin["user_id"] for admin in admins["items"]] == [TELEGRAM_ID]
                assert results[0].get("ok") is False or "error" in results[0]
                if mode == "admins_revoked":
                    monkeypatch.setenv(native.TELEGRAM_GROUP_SCHEDULE_READ, "0")
        if wants_web:
            results = [m["content"] for m in messages if m["role"] == "tool"]
            if not results:
                wrong = "https://example.org/other" if wants_fetch else "模型改写"
                invalid = (
                    {field: target, "offset": 500}
                    if mode == "fetch_revoked" else {field: wrong}
                )
                reply = _proposal(
                    _call("wrong", tool, invalid),
                    _call("exact", tool, {field: target}),
                )
            elif can_send_web:
                assert content in results[-1]
                assert content not in "".join(results[:-1])
            else:
                assert content not in "".join(results)
        async with factory() as update:
            if mode == "privacy_revoked":
                update.add(
                    models["AgentPrivacy"](group_id=-8, user_id=-5, opted_out=True)
                )
                await update.commit()
            elif mode == "edited":
                edited = await update.get(AgentScheduledTask, row.id)
                assert edited is not None
                edited.revision += 1
                edited.next_run_at = now + timedelta(hours=1)
                edited.lease_until = None
                await update.commit()
        return LLMToolCompletionResult(
            reply,
            "stop", None, None, None, None, "ok", 0,
        )

    monkeypatch.setattr(adapter, "request", request)
    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)
    firing = now + timedelta(minutes=2)
    assert await runner.execute_task(row.id, now=firing, force=True) is None
    assert await runner.execute_task(row.id, now=firing) is None
    assert not observed and not calls
    assert await runner.run_due_tasks(now=firing) == 1
    await db.refresh(row)
    expected = {
        "delivered": runner.RESULT_SPOKE,
        "foreground_only": runner.RESULT_SPOKE,
        "history": runner.RESULT_SPOKE,
        "context_revoked": runner.RESULT_SKIPPED_DISABLED,
        "unknown_receipt": runner.RESULT_UNKNOWN,
        "privacy_revoked": runner.RESULT_SKIPPED_DISABLED,
        "wrong_bot": runner.RESULT_SKIPPED_OFFLINE,
        "switch_off": runner.RESULT_SKIPPED_OFFLINE,
        "creator_left": runner.RESULT_CREATOR_LEFT,
        "edited": "",
        "read_ok": runner.RESULT_SPOKE,
        "read_revoked": runner.RESULT_SKIPPED_DISABLED,
        "read_disabled": runner.RESULT_SKIPPED_DISABLED,
        "read_not_confirmed": runner.RESULT_SKIPPED_DISABLED,
        "read_ignored": runner.RESULT_FAILED,
        "web_ok": runner.RESULT_SPOKE,
        "web_revoked": runner.RESULT_SKIPPED_DISABLED,
        "web_no_grant": runner.RESULT_SKIPPED_DISABLED,
        "admins_ok": runner.RESULT_SPOKE,
        "admins_revoked": runner.RESULT_SKIPPED_DISABLED,
        "admins_no_grant": runner.RESULT_SKIPPED_DISABLED,
        "fetch_ok": runner.RESULT_SPOKE,
        "fetch_revoked": runner.RESULT_SKIPPED_DISABLED,
        "fetch_no_grant": runner.RESULT_SKIPPED_DISABLED,
        "fetch_invalid": runner.RESULT_SKIPPED_DISABLED,
    }
    assert row.last_result == expected[mode], (row.last_error, calls, len(observed))
    no_model = {
        "wrong_bot", "switch_off", "creator_left", "read_disabled",
        "read_not_confirmed", "web_no_grant", "admins_no_grant",
        "fetch_no_grant", "fetch_invalid",
    }
    read_api = mode in {"read_ok", "read_revoked"}
    admins_api = mode in {"admins_ok", "admins_revoked"}
    two_turns = read_api or admins_api or ran_web
    assert len(observed) == (0 if mode in no_model else (2 if two_turns else 1))
    assert provider.await_count == int(ran_web)
    assert calls.count("getChat") == calls.count("getChatMemberCount") == read_api
    assert calls.count("getChatAdministrators") == admins_api
    if mode == "creator_left":
        assert row.status == "paused"
    delivered = mode in {
        "delivered", "history", "foreground_only", "read_ok", "web_ok", "admins_ok",
        "fetch_ok",
    }
    attempted = delivered or mode == "unknown_receipt"
    assert calls.count("sendMessage") == attempted
    assert row.run_count == attempted
    expected_output = (
        "本次读第 4 章"
        if delivered and not (history or wants_web or wants_admins)
        else "prior-run-do-not-replay"
    )
    assert row.last_output == expected_output
    assert row.lease_until is None
    assert await runner.run_due_tasks(now=firing) == 0
    assert len((await db.scalars(select(models["GroupAgentMessage"]))).all()) == 5  # noqa: PLR2004


@pytest.mark.asyncio
@pytest.mark.usefixtures("core")
@pytest.mark.parametrize("mode", ["sent", "unconfirmed", "no_grant"])
async def test_group_file_wake_bypasses_model_but_requires_original_lease_and_grant(
    monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent import schedule_runner as runner
    from src.plugins.yawn_core.yawn_agent import (
        telegram_group_media_computer_ports as media,
    )
    from src.plugins.yawn_core.yawn_agent import telegram_group_member
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.telegram_group_schedule_wake import (
        TelegramWakeRoute,
    )

    _, bot = _bot()
    route = TelegramWakeRoute(bot, bot.adapter, GROUP_ID, TELEGRAM_ID)
    snapshot: Any = SimpleNamespace(
        bot_id=-4, group_id=-8, creator_user_id=-5,
        confirmed_read=None if mode == "no_grant" else "computer_do",
        instruction=(
            '用[computer_do] {"capability":"doc.csv_to_xlsx",'
            '"args":{"path":"sandbox:inbox/sales.csv"}}'
        ),
    )
    config = AsyncMock(return_value=object())
    monkeypatch.setattr(runner, "_telegram_wake_config", config)
    monkeypatch.setattr(telegram_group_member, "current_group_member", AsyncMock(
        return_value=SimpleNamespace(
            status="creator", user=SimpleNamespace(is_bot=False),
        ),
    ))

    async def execute(_bot: Any, **kwargs: Any) -> str:
        assert _bot is bot and kwargs["room"] == GROUP_ID
        assert kwargs["actor"] == TELEGRAM_ID and await kwargs["current"]()
        assert kwargs["source"].startswith('{"capability":"doc.csv_to_xlsx"')
        config.return_value = None
        assert not await kwargs["current"]()
        return mode

    process = AsyncMock(side_effect=execute)
    monkeypatch.setattr(media, "run_group_file_kit", process)
    result = await runner._run_telegram_agent(route, snapshot, ScheduleSettings())
    assert result.result == {
        "sent": runner.RESULT_SPOKE, "unconfirmed": runner.RESULT_UNKNOWN,
        "no_grant": runner.RESULT_SKIPPED_DISABLED,
    }[mode]
    assert process.await_count == int(mode != "no_grant")
    assert not result.preview
