"""Real configured matcher and original QQ dispatcher; no live accounts or provider."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from test_telegram_private_personal_tools import _client, _db_tables, clock
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

__all__ = ["chat", "clock", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_model_reads_only_own_scoped_counts_and_validated_persona(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: datetime,
) -> None:
    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.countdowns import (
        run_scoped_countdown,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.mood import (
        run_scoped_mood,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.notes import (
        run_scoped_notes,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.personal import (
        personal_fact_scope,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateProfile,
        provision_telegram_private_profile,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        memory as private_memory,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        persona as private_persona,
    )

    await _db_tables(chat, AgentMemory)
    matcher, ask, _ = await _client(
        pilot,
        chat,
        monkeypatch,
        tmp_path,
        settings={
            "YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT": str(tmp_path),
        },
    )
    own = _scope("12")
    try:
        for key, label in [
            (_scope("14"), "其他Bot"),
            (_scope("12", TELEGRAM_ID + 1), "其他用户"),
            (_scope("12", canonical=_STORAGE_ID - 1), "旧绑定"),
            (own, "冬青"),
        ]:
            profile = TelegramPrivateProfile(
                {
                    "mode": "custom",
                    "card": {"schema_version": 3, "name": label, "self_name": "小树"},
                    "history": [{
                        "action": "preset" if key == own else "reset",
                        "at": "2026-12-08T09:00:00+08:00",
                        "actor": "not-for-model",
                        "card": {"schema_version": 3, "name": "旧人设不要回显"},
                    }],
                },
                {"unapproved_field": "not-for-model"},
            )
            assert provision_telegram_private_profile(tmp_path, key, profile)
            run_scoped_notes(
                tmp_path, key, {"action": "add", "content": f"私密{label}"}, clock, 1
            )
            if key != own:
                run_scoped_notes(
                    tmp_path, key, {"action": "add", "content": "私密其他"}, clock, 2
                )
        run_scoped_mood(
            tmp_path, own,
            {"action": "log", "score": 4, "note": "私密心情"}, clock, 1,
        )
        run_scoped_countdown(
            tmp_path, own,
            {"action": "add", "date": "2027-01-01", "title": "私密日期"}, clock, 1,
        )
        assert provision_telegram_private_agenda(
            tmp_path,
            own,
            (TelegramAgendaItem(1, "task", "私密待办标题", None, done=False),),
        )
        async with chat.factory() as db:
            for uid, scope, value in [
                (_STORAGE_ID, personal_fact_scope(12), "私密记忆文字"),
                (_STORAGE_ID, personal_fact_scope(14), "其他机器人的记忆"),
                (_STORAGE_ID - 1, personal_fact_scope(12), "旧绑定的记忆"),
                (_STORAGE_ID, private_memory.PRIVATE_SCOPE, "其他平台私聊"),
            ]:
                await private_memory.remember(
                    db, uid, "hobby", value, now=clock, memory_scope=scope
                )
            await db.commit()
        result = await ask("我在这里存了哪些资料", "my_data", {"action": "summary"})
        assert result["ok"]
        assert result["result"]["stored"] == {
            "profiles": 1,
            "notes": 1,
            "moods": 1,
            "countdowns": 1,
            "todos": 1,
            "agenda_reminders": 0,
            "explicit_agent_memories": 1,
        }
        assert "私密" not in str(result)
        card = await ask("看看和我聊天时的人设", "my_persona", {"action": "view"})
        assert card["result"] == {
            "source": "本人专属",
            "name": "冬青",
            "self_name": "小树",
            "speaking_style": "",
            "can_edit": False,
        }
        options = private_persona.tool_options()["presets"]
        assert options
        monkeypatch.setattr(
            private_persona, "library_choices",
            lambda: pytest.fail("QQ library accessed"),
        )
        result = await ask("有什么内置人设模板", "my_persona", {"action": "options"})
        assert result["result"] == {"presets": options}
        result = await ask("查看我的私聊人设历史", "my_persona", {"action": "history"})
        assert result["result"] == {
            "history": [{"action": "preset", "at": "2026-12-08T09:00:00+08:00"}],
        }
        policy = private_persona.load_policy()
        monkeypatch.setattr(private_persona, "load_policy", lambda: policy)
        policy.allow_presets = False
        result = await ask("再查内置人设模板", "my_persona", {"action": "options"})
        assert result["result"] == {"presets": []}
        for name, args in [
            ("my_data", {"action": "wipe", "confirm": True}),
            ("my_data", {"action": "summary", "user_id": 2}),
            ("my_persona", {"action": "set", "fields": {"name": "偷改"}}),
            ("my_persona", {"action": "history"}),
        ]:
            assert not (await ask("试试别的操作", name, args))["ok"]
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_operator_status_requires_native_telegram_superuser_even_after_discovery(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.plugins.yawn_core import superuser
    from src.plugins.yawn_core.yawn_agent.private import services as private_services

    admins = {str(TELEGRAM_ID), f"qq:{TELEGRAM_ID}", f"telegram:{TELEGRAM_ID + 1}"}
    monkeypatch.setattr(superuser, "superuser_ids", lambda: frozenset(admins))
    monkeypatch.setattr(
        private_services,
        "bot_status",
        lambda *_a, **_k: pytest.fail("QQ admin service accessed"),
    )
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    try:
        family = await ask("我能使用什么账号工具", "open_tools", {"family": "account"})
        tools = {item["tool"] for item in family["result"]["tools"]}
        assert not (tools & {"webui_account", "feedback", "bot_status", "offers"})
        assert not (await ask("查看系统状态", "bot_status", {}))["ok"]
        admins.add(f"telegram:{TELEGRAM_ID}")
        result = await ask("检查机器人运行状态", "bot_status", {})
        assert result["ok"] and set(result["result"]) == {
            "platform",
            "private_agent",
            "process_uptime",
        }
        assert result["result"]["private_agent"] == "active"
        assert not (await ask("查看全站用户", "bot_status", {"users": True}))["ok"]

        def revoke_during_read() -> str:
            admins.clear()
            return "discard this result"

        monkeypatch.setattr(private_services, "bot_uptime", revoke_during_read)
        revoked = await ask("再看一下", "bot_status", {})
        assert not revoked["ok"] and "discard" not in str(revoked)
        assert not (await ask("再试一次", "bot_status", {}))["ok"]
    finally:
        matcher.destroy()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_missing_bindings_and_forged_scopes_cannot_reach_qq_views(
    tmp_path: Path, clock: datetime
) -> None:
    from dataclasses import replace
    from unittest.mock import AsyncMock, Mock

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.personal import (
        PersonalTools,
    )
    from src.plugins.yawn_core.yawn_agent.private.tools import (
        TOOLS_BY_NAME,
        PrivateToolContext,
        execute_private_tool,
    )

    key = _scope("12")
    incoming = IncomingMessage(key.actor.user, key.actor.user, "1", "查看我的数据")
    # An authorized guest without the exact local enrollment triple is not enough.
    personal = PersonalTools(
        key,
        incoming,
        Mock(side_effect=AssertionError),
        AsyncMock(return_value=True),
        lambda: None,
        profile_root=tmp_path,
    )
    pool = (TOOLS_BY_NAME["my_data"],)
    assert "my_data" not in {leaf.tool.name for leaf in personal.projection(pool)}
    activated = replace(personal, enrolled=lambda: True)
    forwarded = replace(activated, incoming=replace(incoming, forwarded=True))
    assert not forwarded.projection(pool)
    (leaf,) = activated.projection(pool)
    ctx = PrivateToolContext(
        None,
        key.actor.storage_user_id,
        key.bot_id,
        [],
        clock,
        tool_view={"my_data": leaf.tool},
    )
    # A discovered schema without its scoped runner cannot drop into the QQ store.
    assert not (await execute_private_tool("my_data", {"action": "summary"}, ctx))["ok"]
    ctx.scoped_leaf_runners = {"my_data": leaf.run}
    for forged in (replace(ctx, bot_id=99), replace(ctx, user_id=TELEGRAM_ID)):
        assert not (
            await execute_private_tool("my_data", {"action": "summary"}, forged)
        )["ok"]


@pytest.mark.asyncio
async def test_offer_settings_and_statistics_never_expose_reminders_or_history_contents(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.plugins.yawn_core.data_models.telegram_private_access import (
        TelegramPrivateAccess,
    )
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.telegram_private_access import (
        record_telegram_private_start,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        offers as telegram_private_offers,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        provision_telegram_private_record,
    )
    from src.plugins.yawn_core.yawn_agent.private.proactive.policy import OfferSettings

    await _db_tables(chat, TelegramPrivateAccess)
    async with chat.factory() as db:
        await record_telegram_private_start(db, 12, TELEGRAM_ID, 1)
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OFFERS", "1")
    monkeypatch.setattr(private_agent_config, "private_agent_proactive", True)
    monkeypatch.setattr(telegram_private_offers, "load_settings", OfferSettings)
    matcher, ask, _ = await _client(
        pilot,
        chat,
        monkeypatch,
        tmp_path,
        settings={
            "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
            "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS": "1",
            "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS_ROOT": str(tmp_path),
        },
    )
    try:
        for key, interval in [(_scope("12"), 7), (_scope("13"), 14)]:
            assert provision_telegram_private_record(
                tmp_path,
                key,
                TelegramPrivateRecord.REMINDERS,
                {
                    "reminders": [{"content": "私密提醒原文"}],
                    "offers": {
                        "prefs": {"enabled": False, "interval_hours": interval},
                        "log": [
                            {
                                "status": "sent",
                                "outcome": "accepted",
                                "items": [{"what": "私密提议原文"}],
                            }
                        ],
                    },
                },
            )
        status = await ask("主动提议的设置是什么", "offers", {"action": "status"})
        assert status["result"] == {
            "settings": {"on": False, "own_choice": True, "every_hours": 7.0}
        }
        history = await ask("过去有多少提议", "offers", {"action": "history"})
        assert history["result"]["stats"]["accepted"] == 1 and "私密" not in str(
            history
        )
        assert not (await ask("帮我改设置", "offers", {"action": "on"}))["ok"]
        monkeypatch.delenv("YAWN_TELEGRAM_PRIVATE_PILOT_OFFERS")
        assert not (await ask("重试", "offers", {"action": "status"}))["ok"]
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_model_lists_original_reminders_only_on_owners_explicit_request(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        provision_telegram_private_record,
    )

    monkeypatch.setattr(private_agent_config, "private_agent_proactive", True)
    matcher, ask, captured = await _client(
        pilot,
        chat,
        monkeypatch,
        tmp_path,
        settings={
            "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
            "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS": "1",
            "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS_ROOT": str(tmp_path),
        },
    )
    text = "查看我的私聊提醒"
    try:
        for scope, title in (
            (_scope("12"), "本人报告"),
            (_scope("13"), "其他机器人的报告"),
            (_scope("12", TELEGRAM_ID + 1), "他人报告"),
            (_scope("12", canonical=_STORAGE_ID - 1), "旧绑定报告"),
        ):
            same = {
                "id": 1,
                "title": title,
                "content": "私密提醒正文",
                "due": "2099-12-07 18:00",
                "repeat": "none",
            }
            assert provision_telegram_private_record(
                tmp_path,
                scope,
                TelegramPrivateRecord.REMINDERS,
                {
                    "reminders": [
                        same,
                        {**same, "id": 2, "title": "已发出的报告", "done": True},
                    ]
                },
            )
        assert not (await ask("今天心情不错", "reminders", {"action": "list"}))["ok"]
        found = await ask(text, "reminders", {"action": "list"})
        assert found["result"] == {
            "total": 1,
            "reminders": [{"id": 1, "title": "本人报告", "due": "2099-12-07 18:00"}],
        }
        assert "私密提醒正文" not in str(captured)
        assert not (await ask(text, "reminders", {"action": "cancel", "id": 1}))["ok"]
        assert not (
            await ask(text, "reminders", {"action": "list", "user_id": TELEGRAM_ID + 1})
        )["ok"]
        monkeypatch.setattr(private_agent_config, "private_agent_proactive", False)
        assert not (await ask(text, "reminders", {"action": "list"}))["ok"]
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_mood_uses_exact_owner_input_and_only_its_scoped_record(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: datetime,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.mood import (
        run_scoped_mood,
    )

    matcher, ask, captured = await _client(pilot, chat, monkeypatch, tmp_path)
    request = "记录我的心情 4 分：散步之后好多了"
    valid = {"action": "log", "score": 4, "note": "散步之后好多了"}
    history = {"action": "history", "days": 7}
    view = "查看我的心情记录"
    try:
        other = dict(valid, note="其他机器人的记录")
        assert "logged" in run_scoped_mood(tmp_path, _scope("13"), other, clock, 1)
        assert not (await ask("今天随便聊聊", "mood", valid))["ok"]
        assert not (await ask(request, "mood", dict(valid, note="模型替我写")))["ok"]
        assert (await ask(request, "mood", valid))["result"]["logged"]["note"] == valid[
            "note"
        ]
        assert not (await ask(view, "mood", dict(history, days=30)))["ok"]
        result = await ask(view, "mood", history)
        assert result["ok"]
        (entry,) = result["result"]["entries"]
        assert entry["note"] == valid["note"]
        assert entry["score"] == valid["score"]
        system_messages = [m for m in captured["initial"] if m["role"] == "system"]
        assert valid["note"] not in str(system_messages)
        assert other["note"] not in str(result)
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_notes_are_explicit_and_stay_in_the_bound_notebook(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: datetime,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.notes import (
        run_scoped_notes,
    )

    matcher, ask, captured = await _client(pilot, chat, monkeypatch, tmp_path)
    first = {"action": "add", "content": "周末去图书馆", "tag": "读书"}
    second = {"action": "add", "content": "手稿需要复查", "tag": "写作"}
    lookup = {"action": "search", "keyword": "图书馆"}
    try:
        other = dict(first, content="图书馆的其他机器人笔记")
        assert "saved" in run_scoped_notes(tmp_path, _scope("13"), other, clock, 1)
        assert not (await ask("聊聊我的计划", "notes", {"action": "list"}))["ok"]
        assert not (await ask("保存我的笔记：周末去图书馆", "notes", second))["ok"]
        for row, expected_id in ((first, 1), (second, 2)):
            command = f"保存我的笔记【{row['tag']}】：{row['content']}"
            saved = await ask(command, "notes", row)
            assert saved["result"]["saved"]["id"] == expected_id
            assert saved["result"]["saved"]["tag"] == row["tag"]
        pinned = await ask("置顶笔记 #1", "notes", {"action": "pin", "id": 1})
        assert pinned["result"]["note"]["pinned"]
        listing = await ask("查看我的笔记", "notes", {"action": "list"})
        assert [row["id"] for row in listing["result"]["notes"]] == [1, 2]
        request = "查看我的笔记【写作】 最近1条"
        slim = {"action": "list", "tag": "写作", "limit": 1}
        assert not (await ask(request, "notes", {**slim, "tag": "读书"}))["ok"]
        assert not (await ask(request, "notes", {**slim, "limit": 2}))["ok"]
        selected = await ask(request, "notes", slim)
        assert [row["id"] for row in selected["result"]["notes"]] == [2]
        wrong_tag = await ask(
            "搜索笔记【写作】：图书馆", "notes", {**lookup, "tag": "写作"},
        )
        assert wrong_tag["result"]["notes"] == []
        right_tag = await ask(
            "搜索笔记【读书】：图书馆", "notes", {**lookup, "tag": "读书"},
        )
        assert right_tag["result"]["notes"][0]["id"] == 1
        unpinned = await ask("取消置顶笔记 #1", "notes", {"action": "unpin", "id": 1})
        assert not unpinned["result"]["note"].get("pinned")
        assert not (await ask("搜索笔记：手稿", "notes", lookup))["ok"]
        result = await ask("搜索笔记：图书馆", "notes", lookup)
        assert result["ok"]
        (row,) = result["result"]["notes"]
        assert row["content"] == first["content"]
        assert other["content"] not in str(captured["initial"])
        deleted = await ask("删除笔记 #1", "notes", {"action": "delete", "id": 1})
        assert deleted["result"]["deleted"] == 1
        again = await ask("搜索笔记：图书馆", "notes", lookup)
        assert again["result"]["notes"] == []
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_qq_countdown_leaf_uses_same_record_as_telegram_commands(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: datetime,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.countdowns import (
        handle_telegram_countdown,
    )

    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    request = "添加我的倒数日：2026-12-25 | 提交读书笔记"
    args = {"action": "add", "date": "2026-12-25", "title": "提交读书笔记"}
    scope = _scope("12")
    try:
        assert not (await ask("聊聊日期", "countdowns", args))["ok"]
        assert not (await ask(request, "countdowns", dict(args, notify=True)))["ok"]
        result = await ask(request, "countdowns", args)
        assert result["result"]["added"]["notify"] is False
        assert "提交读书笔记" in handle_telegram_countdown(
            tmp_path, scope, "/倒数日 列表", 100, clock
        )
        listing = await ask("查看我的倒数日", "countdowns", {"action": "list"})
        (entry,) = listing["result"]["countdowns"]
        assert entry["title"] == args["title"]
        deleted = await ask(
            "删除我的倒数日 #1", "countdowns", {"action": "delete", "id": 1}
        )
        assert deleted["result"]["deleted"] == 1
        assert "还没有" in handle_telegram_countdown(
            tmp_path, scope, "/倒数日 列表", 101, clock
        )
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_explicit_web_login_guide_has_no_credential_capabilities(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from unittest.mock import Mock

    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_login as telegram_web_login,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import views

    configured = Mock(return_value="https://example.test/webui/telegram-space")
    monkeypatch.setattr(views, "telegram_space_address", configured)
    issue = Mock(side_effect=AssertionError("The Agent must not generate login codes"))
    monkeypatch.setattr(telegram_web_login.logins, "issue", issue)
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    try:
        request = "如何用 Telegram 登录我的空间？"
        result = await ask(request, "webui_account", {"action": "guide"})
        assert result["ok"]
        payload = result["result"]
        assert payload["login_url"] == configured.return_value
        assert telegram_web_login.LOGIN_COMMAND in payload["next"]
        assert payload["code_valid_seconds"] == telegram_web_login.CODE_SECONDS

        for action in ("setup_code", "ask_password", "sessions", "logout_all"):
            result = await ask(request, "webui_account", {"action": action})
            assert not result["ok"]
        denied = await ask("查查我的最近登录", "webui_account", {"action": "guide"})
        assert not denied["ok"]
        sessions = await ask(
            "查看我的网页登录会话", "webui_account", {"action": "sessions"}
        )
        assert sessions["result"]["active_sessions"] == 0
        assert set(sessions["result"]) == {
            "active_sessions", "scope", "if_suspicious", "login_alert",
        }
        account = await ask(
            "查询我的网页账号状态", "webui_account", {"action": "view"}
        )
        assert account["result"]["opened"]
        forged = await ask(
            "查看我的网页登录设备", "webui_account", {"action": "logout_all"}
        )
        assert not forged["ok"]
        configured.return_value = None
        disabled = await ask(request, "webui_account", {"action": "guide"})
        assert not disabled["ok"]
        issue.assert_not_called()
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_scoped_my_data_reads_real_ledgers_without_spending_or_exposing_text(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: datetime,
) -> None:
    from unittest.mock import AsyncMock

    from src.plugins.yawn_core import affinity_perks
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.web_scope import (
        telegram_private_web_scope,
    )
    from src.plugins.yawn_core.yawn_agent.private import store as private_store
    from src.plugins.yawn_core.yawn_agent.private.computer import telegram_inbox_scope
    from src.plugins.yawn_core.yawn_agent.sandbox import policy as sandbox_policy
    from src.plugins.yawn_core.yawn_agent.web_search import policy as web_search_policy

    monkeypatch.setattr(boot, "_utc_now", lambda: clock)
    monkeypatch.setattr(private_agent_config, "private_agent_tasks_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_task_daily", 8)
    monkeypatch.setattr(web_search_policy, "STATE_DIR", tmp_path)
    settings = web_search_policy.load_settings().model_copy(update={"enabled": True})
    monkeypatch.setattr(web_search_policy, "load_settings", lambda: settings)

    def bonus(base: int, user_id: int, name: str) -> int:
        assert user_id == _STORAGE_ID
        assert name in {"private_task_bonus", "private_web_bonus"}
        return base + 1

    monkeypatch.setattr(affinity_perks, "bonus_limit", bonus)
    key = _scope("12")
    web = telegram_private_web_scope(key, 6, AsyncMock(return_value=True))
    assert web

    def computer_usage(scope: str) -> dict[str, int]:
        assert scope == telegram_inbox_scope(key)
        return {"left": 7}

    monkeypatch.setattr(sandbox_policy, "private_usage_for_scope", computer_usage)
    sandbox = sandbox_policy.SandboxSettings(enabled=True, private_enabled=True)
    monkeypatch.setattr(sandbox_policy, "load_settings", lambda: sandbox)
    day = clock.date().isoformat()
    private_store.update_scoped(
        web.ledger, lambda row: row["flags"].update(web_day=day, web_used=2),
    )
    before = web.ledger.read_bytes()
    update_telegram_background_tasks(
        tmp_path, key, lambda row: row.update(
            flags={"task_day": day, "task_used": 3},
            tasks=[{"private": "不可泄露"}], quota_calendar="beijing",
        )
    )
    update_telegram_background_tasks(
        tmp_path, _scope("14"), lambda row: row.update(
            flags={"task_day": day, "task_used": 1}, quota_calendar="beijing",
        )
    )
    matcher, ask, _ = await _client(
        pilot, chat, monkeypatch, tmp_path,
        settings={
            "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS": "1",
            "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS_ROOT": str(tmp_path),
            "YAWN_TELEGRAM_PRIVATE_PILOT_WEB_DAILY": "6",
            "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS": "1",
            "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_EXECUTION": "1",
        },
    )
    try:
        assert not (await ask("你好", "my_data", {"action": "quota"}))["ok"]
        stats = await ask("查看我的聊天统计", "my_data", {"action": "chat"})
        assert stats["ok"] and "retained_turns" in stats["result"]
        amount = await ask("查询我的今日私聊额度", "my_data", {"action": "quota"})
        assert amount["ok"]
        fields = dict(amount["result"])
        assert "当前 Bot" in fields.pop("scope")
        assert fields == {
            "web_searches_left": 5, "helper_tasks_left": 6, "computer_runs_left": 7,
        }
        sandbox.private_enabled = False
        closed = await ask("查询我的今日私聊额度", "my_data", {"action": "quota"})
        assert closed["ok"] and "computer_runs_left" not in closed["result"]
        assert web.ledger.read_bytes() == before and "不可泄露" not in str(amount)
    finally:
        matcher.destroy()
