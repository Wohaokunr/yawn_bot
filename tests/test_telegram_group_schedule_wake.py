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


def _seed_notice_store(
    monkeypatch: pytest.MonkeyPatch, root: Path, bot_id: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent.group import group_manage

    monkeypatch.setattr(group_manage, "data_dir", lambda: root)
    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "1")
    group_manage.set_policy(-8, {"enabled": True}, actor="test")
    rows = [
        {
            "notice_id": f"tg:{bot}:{room}:{i}", "receipt": i,
            "bot": bot, "chat": room, "content": body,
            "publish_time": "2026-12-10 08:00:00",
        }
        for i, (bot, room, body) in enumerate([
            (bot_id, GROUP_ID, "每人带一本书。"),
            ("601", GROUP_ID, "other-bot-secret"),
            (bot_id, GROUP_ID - 1, "other-room-secret"),
        ], start=1)
    ]
    group_manage.update(-8, lambda record: record.update(telegram_notices=rows))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", [
        "delivered", "privacy_revoked", "wrong_bot", "unknown_receipt", "edited",
        "switch_off", "creator_left", "history", "context_revoked", "foreground_only",
        "read_ok", "read_revoked", "read_disabled", "read_ignored",
        "read_not_confirmed", "web_ok", "web_revoked", "web_no_grant",
        "web_admin_only", "web_admin_lost", "status_ok", "status_no_fingerprint",
        "admins_ok", "admins_revoked", "admins_no_grant",
        "members_ok", "members_revoked", "members_no_grant",
        "notices_ok", "notices_revoked", "notices_no_grant",
        "combo_ok", "combo_partial", "combo_revoked",
        "fetch_ok", "fetch_revoked", "fetch_no_grant", "fetch_invalid",
        "mixed_ok", "mixed_partial", "mixed_revoked", "mixed_tampered", "mixed_pair",
    ],
)
async def test_original_due_runner_dispatches_only_to_bound_telegram_group(  # noqa: C901, PLR0912, PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, mode: str, tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.data_models.agent_scheduled_task import (
        AgentScheduledTask,
    )
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.qq import schedule as qq_schedule
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        context as telegram_group_context,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule as tg_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule_wake as native,
    )
    from src.plugins.yawn_core.yawn_agent.group import dialogue
    from src.plugins.yawn_core.yawn_agent.schedule import execution, runner, store
    from src.plugins.yawn_core.yawn_agent.schedule import wake as wake_source
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_core.yawn_agent.tools.handlers import web
    from src.plugins.yawn_core.yawn_agent.web_search import (
        client as web_search_client,
    )
    from src.plugins.yawn_core.yawn_agent.web_search import (
        policy as web_search_policy,
    )
    from src.plugins.yawn_core.yawn_agent.web_search.output import TtlCache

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
    monkeypatch.setattr(tg_schedule, "get_session", session)
    monkeypatch.setattr(tg_schedule, "now_beijing", lambda: now + timedelta(minutes=2))
    monkeypatch.setattr(tg_schedule, "load_settings", lambda: settings)
    monkeypatch.setattr(qq_schedule, "get_bots", reject_qq_bot_lookup)
    monkeypatch.setattr(runner, "now_beijing", lambda: now + timedelta(minutes=2))
    monkeypatch.setattr(runner, "load_settings", lambda: settings)
    monkeypatch.setattr(runner, "group_runs_today", lambda _group: 0)
    monkeypatch.setattr(runner, "record_run_usage", lambda *_args, **_kw: None)
    monkeypatch.setattr(store.runtime, "active_platforms", lambda: ["telegram"])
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
    wants_status = mode.startswith("status_")
    wants_fetch = mode.startswith("fetch_")
    wants_web = mode.startswith("web_") or wants_fetch
    tool = native.WEB_FETCH_TOOL if wants_fetch else native.WEB_SEARCH_TOOL
    field = "target" if wants_fetch else "query"
    can_send_web = mode in {"web_ok", "fetch_ok", "web_admin_only"}
    ran_web = can_send_web or mode in {"web_revoked", "fetch_revoked"}
    wants_admins = mode.startswith("admins_")
    wants_members = mode.startswith("members_")
    wants_notices = mode.startswith("notices_")
    combo = mode.startswith("combo_")
    mixed = mode.startswith("mixed_")
    pair = mode == "mixed_pair"
    if wants_notices or combo or mixed:
        _seed_notice_store(monkeypatch, tmp_path / "notices", bot.self_id)
    query = "Python 3.10 发布说明"
    url = "https://example.com/reading"
    target = "w1" if mode == "fetch_invalid" else (url if wants_fetch else query)
    content = "离线网页正文" if wants_fetch else "离线搜索摘要"
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_WEB_TOOLS", "1")
    monkeypatch.setenv("AGENT_WEB_SEARCH_API_KEY", "offline")
    monkeypatch.setattr(web_search_policy, "STATE_DIR", tmp_path / "web")
    monkeypatch.setattr(web, "_search_cache", TtlCache())
    monkeypatch.setattr(web, "_fetch_cache", TtlCache())
    if wants_status or mode.startswith("web_admin_") or pair:
        monkeypatch.setattr(web_search_policy, "_store", web_search_policy._Store())
        web_search_policy.save_settings(web_search_policy.WebSearchSettings(
            admin_only=True, member_cooldown_seconds=0,
        ))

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
    pair_fetch = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(web, "DeepSeekWebClient", lambda: SimpleNamespace(
        search=provider, fetch=pair_fetch if pair else provider,
    ))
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
    if wants_status:
        read_prefix = "用[web_search_info] "
    elif wants_read:
        read_prefix = "用[get_group_info] "
    elif wants_admins:
        read_prefix = "用[list_group_admins] "
    elif wants_members:
        read_prefix = "用[list_group_members] "
    elif wants_notices:
        read_prefix = "用[list_group_notices] "
    elif combo:
        read_prefix = "用[list_group_notices,get_group_info] "
    mixed_head = "用[web_search,list_group_notices,get_group_info] "
    mixed_value = json.dumps(
        {"goal": "到点给本群读书提示", "query": query}, ensure_ascii=False
    )
    mixed_names = "get_group_info,list_group_notices,web_search"
    if pair:
        mixed_names = "get_group_info,list_group_notices,web_fetch,web_search"
        mixed_head = f"用[{mixed_names}] "
        mixed_value = json.dumps(
            {"goal": "到点给本群读书提示", "query": query, "target": url},
            ensure_ascii=False,
        )
    row, reused, _ = await store.create_task(
        db,
        group_id=-8, bot_id=int(bot.self_id) if mode == "wrong_bot" else -4,
        creator_user_id=-5, creator_name="Alice", settings=settings, now=now,
        source_kind=wake_source.TELEGRAM_AGENT_SOURCE,
        draft=store.TaskDraft(
            instruction=(
                mixed_head + mixed_value if mixed
                else f"用[{tool}] {target}" if wants_web
                else f"{read_prefix}到点给本群读书提示"
            ),
            schedule={"kind": "once", "delay_minutes": 2},
            mode="agent", mention_creator=False,
        ),
    )
    assert not reused
    if wants_status:
        row.schedule = {
            **row.schedule, native.NATIVE_READ_GRANT: native.WEB_STATUS_TOOL,
        }
        if mode == "status_ok":
            row.schedule = {
                **row.schedule,
                native.NATIVE_READ_FINGERPRINT: native.read_fingerprint(
                    row.instruction
                ),
            }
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
    if wants_members and mode != "members_no_grant":
        row.schedule = {
            **row.schedule, native.NATIVE_READ_GRANT: native.GROUP_MEMBERS_TOOL,
        }
    if wants_notices and mode != "notices_no_grant":
        row.schedule = {
            **row.schedule, native.NATIVE_READ_GRANT: native.GROUP_NOTICES_TOOL,
        }
    if combo:
        row.schedule = {
            **row.schedule,
            native.NATIVE_READ_GRANT: "get_group_info,list_group_notices",
        }
    if mixed:
        approved = mixed_value if mode != "mixed_tampered" else "not approved"
        row.schedule = {
            **row.schedule, native.NATIVE_READ_GRANT: mixed_names,
            native.NATIVE_READ_FINGERPRINT: native.read_fingerprint(
                mixed_head + approved
            ),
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
            if mode == "web_admin_lost" and observed:
                role = "member"
            result = _get_member_payload(role, TELEGRAM_ID)
        elif endpoint == "getChat":
            assert mode in {"read_ok", "read_revoked"} or combo or mixed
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
            assert mode in {"read_ok", "read_revoked"} or combo or mixed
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
        elif wants_status:
            assert {t["function"]["name"] for t in tools} == {"web_search_info"}
        elif wants_read:
            assert {tool["function"]["name"] for tool in tools} == {"get_group_info"}
        elif wants_admins:
            assert {tool["function"]["name"] for tool in tools} == {"list_group_admins"}
        elif wants_members:
            assert {t["function"]["name"] for t in tools} == {"list_group_members"}
        elif wants_notices:
            assert {t["function"]["name"] for t in tools} == {"list_group_notices"}
        elif combo:
            assert {t["function"]["name"] for t in tools} == {
                "get_group_info", "list_group_notices",
            }
        elif mixed:
            assert {t["function"]["name"] for t in tools} == set(mixed_names.split(","))
            web_tool = next(t["function"] for t in tools
                            if t["function"]["name"] == "web_search")
            props = web_tool["parameters"]["properties"]
            assert set(props) == {"query"} and props["query"]["enum"] == [query]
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
        if wants_status:
            status_rows = [m["content"] for m in messages if m["role"] == "tool"]
            if not status_rows:
                reply = _proposal(_call("status", "web_search_info", {}))
            else:
                status = json.loads(status_rows[0])["result"]
                assert "member_left" in status["quota"]
                assert "spent_today_yuan" not in status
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
        if wants_members:
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                reply = _proposal(
                    _call("blocked", "get_group_info", {}),
                    _call("members", "list_group_members", {}),
                )
            else:
                roster = results[-1]["result"]
                assert roster["items"] == [{"name": "Alice", "role": "owner"}]
                assert roster["complete"] is False
                assert results[0].get("ok") is False or "error" in results[0]
                if mode == "members_revoked":
                    monkeypatch.setenv(native.TELEGRAM_GROUP_SCHEDULE_READ, "0")
        if wants_notices:
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                reply = _proposal(_call("read", "list_group_notices", {}))
            else:
                (notice,) = results[0]["result"]["notices"]
                assert notice["content"] == "每人带一本书。"
                if mode == "notices_revoked":
                    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "0")
        if combo:
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if results:
                assert results[0]["result"]["member_count"] == member_count
                if mode != "combo_partial":
                    (notice,) = results[1]["result"]["notices"]
                    assert notice["content"] == "每人带一本书。"
                if mode == "combo_revoked":
                    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "0")
            else:
                reads = [_call("info", "get_group_info", {})]
                if mode != "combo_partial":
                    reads.append(_call("notices", "list_group_notices", {}))
                reply = _proposal(*reads)
        if mixed:
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                # At most two calls per native group round. The pair must
                # include both exact web reads before reading group metadata.
                reply = _proposal(
                    _call("page", "web_fetch", {"target": url}) if pair else
                    _call("wrong", "web_search", {"query": "模型改写"}),
                    _call("exact", "web_search", {"query": query}),
                )
            elif len(results) == len(("wrong", "exact")):
                if pair:
                    assert results[0]["ok"] and "读书资料" in str(results[0])
                else:
                    assert not results[0]["ok"] and content not in str(results[0])
                assert content in str(results[1])
                reads = [_call("info", "get_group_info", {})]
                if mode != "mixed_partial":
                    reads.append(_call("notices", "list_group_notices", {}))
                reply = _proposal(*reads)
            else:
                assert results[2]["result"]["member_count"] == member_count
                if mode != "mixed_partial":
                    assert "每人带一本书" in str(results[3])
                if mode == "mixed_revoked":
                    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "0")
        if wants_web:
            results = [m["content"] for m in messages if m["role"] == "tool"]
            if not results:
                wrong = "https://example.org/other" if wants_fetch else "模型改写"
                invalid: dict[str, object] = (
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
        "delivered": execution.RESULT_SPOKE,
        "foreground_only": execution.RESULT_SPOKE,
        "history": execution.RESULT_SPOKE,
        "context_revoked": execution.RESULT_SKIPPED_DISABLED,
        "unknown_receipt": execution.RESULT_UNKNOWN,
        "privacy_revoked": execution.RESULT_SKIPPED_DISABLED,
        "wrong_bot": execution.RESULT_SKIPPED_OFFLINE,
        "switch_off": execution.RESULT_SKIPPED_OFFLINE,
        "creator_left": execution.RESULT_CREATOR_LEFT,
        "edited": "",
        "read_ok": execution.RESULT_SPOKE,
        "read_revoked": execution.RESULT_SKIPPED_DISABLED,
        "read_disabled": execution.RESULT_SKIPPED_DISABLED,
        "read_not_confirmed": execution.RESULT_SKIPPED_DISABLED,
        "read_ignored": execution.RESULT_FAILED,
        "web_ok": execution.RESULT_SPOKE,
        "web_admin_only": execution.RESULT_SPOKE,
        "web_admin_lost": execution.RESULT_SKIPPED_DISABLED,
        "status_ok": execution.RESULT_SPOKE,
        "status_no_fingerprint": execution.RESULT_SKIPPED_DISABLED,
        "web_revoked": execution.RESULT_SKIPPED_DISABLED,
        "web_no_grant": execution.RESULT_SKIPPED_DISABLED,
        "admins_ok": execution.RESULT_SPOKE,
        "admins_revoked": execution.RESULT_SKIPPED_DISABLED,
        "admins_no_grant": execution.RESULT_SKIPPED_DISABLED,
        "members_ok": execution.RESULT_SPOKE,
        "members_revoked": execution.RESULT_SKIPPED_DISABLED,
        "members_no_grant": execution.RESULT_SKIPPED_DISABLED,
        "notices_ok": execution.RESULT_SPOKE,
        "notices_revoked": execution.RESULT_SKIPPED_DISABLED,
        "notices_no_grant": execution.RESULT_SKIPPED_DISABLED,
        "combo_ok": execution.RESULT_SPOKE,
        "combo_partial": execution.RESULT_FAILED,
        "combo_revoked": execution.RESULT_SKIPPED_DISABLED,
        "fetch_ok": execution.RESULT_SPOKE,
        "fetch_revoked": execution.RESULT_SKIPPED_DISABLED,
        "fetch_no_grant": execution.RESULT_SKIPPED_DISABLED,
        "fetch_invalid": execution.RESULT_SKIPPED_DISABLED,
        "mixed_ok": execution.RESULT_SPOKE,
        "mixed_pair": execution.RESULT_SPOKE,
        "mixed_partial": execution.RESULT_FAILED,
        "mixed_revoked": execution.RESULT_SKIPPED_DISABLED,
        "mixed_tampered": execution.RESULT_SKIPPED_DISABLED,
    }
    assert row.last_result == expected[mode], (row.last_error, calls, len(observed))
    no_model = {
        "wrong_bot", "switch_off", "creator_left", "read_disabled",
        "read_not_confirmed", "web_no_grant", "admins_no_grant",
        "fetch_no_grant", "fetch_invalid", "members_no_grant", "notices_no_grant",
        "mixed_tampered", "status_no_fingerprint",
    }
    mixed_ran = mixed and mode not in no_model
    read_api = mode in {"read_ok", "read_revoked"} or combo or mixed_ran
    admins_api = mode in {"admins_ok", "admins_revoked"}
    members_api = mode in {"members_ok", "members_revoked"}
    notices_read = mode in {"notices_ok", "notices_revoked"}
    two_turns = (
        read_api or admins_api or ran_web or members_api or notices_read
        or wants_status or mode == "web_admin_lost"
    )
    turns = 3 if mixed_ran else 2 if two_turns else 1
    assert len(observed) == (0 if mode in no_model else turns)
    assert provider.await_count == int(ran_web or mixed_ran)
    assert pair_fetch.await_count == int(pair)
    assert calls.count("getChat") == calls.count("getChatMemberCount") == read_api
    assert calls.count("getChatAdministrators") == admins_api
    if mode == "creator_left":
        assert row.status == "paused"
    delivered = mode in {
        "delivered", "history", "foreground_only", "read_ok", "web_ok", "admins_ok",
        "fetch_ok", "members_ok", "notices_ok", "combo_ok", "mixed_ok",
        "status_ok", "web_admin_only", "mixed_pair",
    }
    attempted = delivered or mode == "unknown_receipt"
    assert calls.count("sendMessage") == attempted
    assert row.run_count == attempted
    scoped = (
        history or wants_web or wants_admins or wants_members or wants_notices or combo
        or mixed or wants_status
    )
    expected_output = (
        "本次读第 4 章" if delivered and not scoped else "prior-run-do-not-replay"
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
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        media_computer_ports as media,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        member as telegram_group_member,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule as tg_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.schedule_wake import (
        TelegramWakeRoute,
    )
    from src.plugins.yawn_core.yawn_agent.schedule import execution
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.yawn_telegram_adapter import Adapter

    _, bot = _bot()
    assert isinstance(bot.adapter, Adapter)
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
    monkeypatch.setattr(tg_schedule, "_telegram_wake_config", config)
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
    result = await tg_schedule._run_telegram_agent(route, snapshot, ScheduleSettings())
    assert result.result == {
        "sent": execution.RESULT_SPOKE, "unconfirmed": execution.RESULT_UNKNOWN,
        "no_grant": execution.RESULT_SKIPPED_DISABLED,
    }[mode]
    assert process.await_count == int(mode != "no_grant")
    assert not result.preview



@pytest.mark.asyncio
@pytest.mark.usefixtures("core")
@pytest.mark.parametrize("mode", ["ok", "read_fails", "revoked", "changed"])
async def test_combined_file_wake_collects_group_summary_before_running_kit(
    monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        media_computer_ports as media,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        member as telegram_group_member,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        reader as telegram_group_reader,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule as tg_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule_wake as wake,
    )
    from src.plugins.yawn_core.yawn_agent.schedule import execution
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.yawn_telegram_adapter import Adapter

    _, bot = _bot()
    assert isinstance(bot.adapter, Adapter)
    route = wake.TelegramWakeRoute(bot, bot.adapter, GROUP_ID, TELEGRAM_ID)
    instruction = (
        '用[get_group_info,computer_do] {"capability":"doc.csv_to_xlsx",'
        '"args":{"path":"sandbox:inbox/sales.csv"}}'
    )
    snapshot: Any = SimpleNamespace(
        bot_id=-4, group_id=-8, creator_user_id=-5,
        confirmed_read="computer_do,get_group_info", instruction=instruction,
        confirmed_read_fingerprint=wake.read_fingerprint(
            instruction if mode != "changed" else "different approved source"
        ),
    )
    monkeypatch.setenv(wake.TELEGRAM_GROUP_SCHEDULE_FILES, "1")
    grant = True
    monkeypatch.setattr(wake.TelegramWakeRoute, "allows_read_tool",
                        lambda *_: grant)
    config = AsyncMock(return_value=object())
    monkeypatch.setattr(tg_schedule, "_telegram_wake_config", config)
    monkeypatch.setattr(telegram_group_member, "current_group_member", AsyncMock(
        return_value=SimpleNamespace(
            status="creator", user=SimpleNamespace(is_bot=False),
        ),
    ))

    async def group_info() -> dict[str, Any]:
        nonlocal grant
        if mode == "read_fails":
            msg = "no verified group info"
            raise ValueError(msg)
        if mode == "revoked":
            grant = False
        return {"group_name": "合成读书群", "member_count": 12, "group_id": GROUP_ID}

    read = AsyncMock(side_effect=group_info)
    monkeypatch.setattr(telegram_group_reader, "telegram_group_reader",
                        lambda *_a, **_kw: SimpleNamespace(group_info=read))

    async def execute(_bot: Any, **kwargs: Any) -> str:
        assert _bot is bot and kwargs["room"] == GROUP_ID
        assert kwargs["actor"] == TELEGRAM_ID and await kwargs["current"]()
        assert kwargs["caption"] == "合成读书群：当前成员 12 人"
        assert kwargs["source"].startswith('{"capability":"doc.csv_to_xlsx"')
        return "sent"

    run_kit = AsyncMock(side_effect=execute)
    monkeypatch.setattr(media, "run_group_file_kit", run_kit)
    result = await tg_schedule._run_telegram_agent(route, snapshot, ScheduleSettings())
    assert result.result == {
        "ok": execution.RESULT_SPOKE, "read_fails": execution.RESULT_FAILED,
        "revoked": execution.RESULT_SKIPPED_DISABLED,
        "changed": execution.RESULT_SKIPPED_DISABLED,
    }[mode]
    assert run_kit.await_count == int(mode == "ok")
    assert read.await_count == int(mode != "changed")
    assert not result.preview
