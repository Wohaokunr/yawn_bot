"""Configured QQ tool dispatcher on synthetic Telegram DMs; no external I/O."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import select
from test_telegram_configured_tool_contract import _tool_call
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.fixture
def clock() -> datetime:
    return datetime(2026, 12, 8)  # noqa: DTZ001 - DB time is naive Beijing time


async def _db_tables(chat: Any, *models: Any) -> None:
    async with chat.factory() as db:
        conn = await db.connection()
        await conn.run_sync(
            lambda sync: chat.user.metadata.create_all(
                sync, tables=[model.__table__ for model in models]
            )
        )
        await db.commit()


async def _client(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    settings: dict[str, str] | None = None,
) -> tuple[Any, Any, Any]:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    cfg = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        ),
        "YAWN_TELEGRAM_PRIVATE_PILOT_PROFILE_ROOT": str(tmp_path),
        "YAWN_TELEGRAM_PRIVATE_PILOT_MEMORY_ROOT": str(tmp_path),
        **(settings or {}),
    }
    requested: dict[str, Any] = {}
    captured: dict[str, Any] = {}
    turn = 0
    function = "use_tool"

    async def complete(messages: list[Any], tools: Any, *, tool_choice: str) -> Any:
        del tool_choice
        if messages[-1]["role"] != "tool":
            assert {"open_tools", "use_tool"} <= {t["function"]["name"] for t in tools}
            captured["initial"] = messages
            return _tool_call("try", function, requested).choices[0].message
        captured["response"] = json.loads(messages[-1]["content"])
        return ChatCompletionMessage(role="assistant", content="测试回复。")

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=cfg, complete=complete
    )
    assert matcher is not None

    async def invoke(text: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        nonlocal turn, function
        captured.clear()
        requested.clear()
        function = "open_tools" if name == "open_tools" else "use_tool"
        requested.update(args if name == "open_tools" else {"tool": name, "args": args})
        update = _update(text)
        turn += 1
        update["message"]["message_id"] += turn
        await bot.handle_event(Event.parse_event(update))
        assert sent[-1]["text"] == "测试回复。"
        return captured["response"]

    return matcher, invoke, captured


@pytest.mark.asyncio
async def test_original_private_tools_use_fresh_actor_and_bot_scoped_facts(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clock: datetime,
) -> None:
    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.personal import (
        personal_fact_scope,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.text_pilot import (
        telegram_note_scope,
    )
    from src.plugins.yawn_core.yawn_agent.private import memory as private_memory

    await _db_tables(chat, AgentMemory)
    matcher, ask, captured = await _client(pilot, chat, monkeypatch, tmp_path)
    try:
        async with chat.factory() as db:
            for uid, scope, text in [
                (_STORAGE_ID, personal_fact_scope(34), "另一机器人"),
                (_STORAGE_ID - 1, personal_fact_scope(12), "另一成员"),
                (TELEGRAM_ID, private_memory.PRIVATE_SCOPE, "旧其他平台"),
                (_STORAGE_ID, telegram_note_scope(12), "本地命令专用"),
            ]:
                await private_memory.remember(
                    db, uid, "hobby", text, now=clock, memory_scope=scope
                )
            await db.commit()
        plain = await ask("今天天气如何", "recall", {})
        assert plain["ok"] is False
        save = await ask(
            "记住我的爱好：素描",
            "remember_about_me",
            {"key": "hobby", "content": "素描"},
        )
        assert save["ok"] and save["result"]["saved"]
        forged = await ask(
            "记住我的爱好：素描",
            "remember_about_me",
            {"key": "hobby", "content": "改写原文"},
        )
        assert forged["ok"] is False
        read = await ask("查看你记住的我的爱好", "recall", {})
        assert [row["content"] for row in read["result"]["remembered"]] == ["素描"]
        assert "素描" not in str(
            captured["initial"]
        )  # earlier fact turn not saved to chat history
        denied = await ask("忘记我的爱好", "forget_about_me", {"include_groups": True})
        assert denied["ok"] is False
        deleted = await ask("忘记我的爱好", "forget_about_me", {"key": "hobby"})
        assert deleted["result"]["removed"] == ["hobby"]
        assert not (await ask("查看你记住的我的私聊资料", "recall", {}))["result"][
            "remembered"
        ]
        async with chat.factory() as db:
            remaining = (await db.scalars(select(AgentMemory.content).where(
                AgentMemory.memory_type != "forget_filter"
            ))).all()
            assert await db.scalar(select(AgentMemory.content).where(
                AgentMemory.memory_type == "forget_filter",
                AgentMemory.scope == personal_fact_scope(12),
                AgentMemory.subject_user_id == _STORAGE_ID,
                AgentMemory.group_id.is_(None),
            ))
            assert set(remaining) == {
                "另一机器人",
                "另一成员",
                "旧其他平台",
                "本地命令专用",
            }

        help_result = await ask(
            "我可以用什么签到命令",
            "list_commands",
            {"query": "签到", "scene": "private"},
        )
        assert help_result["ok"]
        assert any(
            item["command"] == "/签到" for item in help_result["result"]["commands"]
        )
        assert not (await ask("管理群", "list_commands", {"scene": "group"}))["ok"]
        prefs = await ask("私聊回复长短", "chat_prefs", {"action": "get"})
        assert prefs["ok"] and "reply_length" in prefs["result"]
        assert not (
            await ask("改设置", "chat_prefs", {"action": "set", "call_me": "测试"})
        )["ok"]
        before = await ask("查看我的聊天偏好", "chat_prefs", {"action": "get"})
        assert before["result"]["checkin_nudge"] is None
        exact = "设置我的聊天偏好：签到提醒 08:30"
        forged_pref = await ask(
            exact, "chat_prefs", {"action": "set", "checkin_nudge": "09:30"},
        )
        assert not forged_pref["ok"]
        changed = await ask(
            exact, "chat_prefs", {"action": "set", "checkin_nudge": "08:30"},
        )
        assert changed["result"] == {"changed": ["checkin_nudge"], "saved": True}
        public = await ask("私聊回复长短", "chat_prefs", {"action": "get"})
        assert "checkin_nudge" not in public["result"]
        after = await ask("查看我的聊天偏好", "chat_prefs", {"action": "get"})
        assert after["result"]["checkin_nudge"] == "08:30"
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_self_checkin_reuses_qq_service_only_for_current_bound_group(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import AsyncMock

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.data_models.affinity_event import AffinityEvent
    from src.plugins.yawn_core.data_models.agent_memory import AgentPrivacy
    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.data_models.checkin_record import CheckinRecord
    from src.plugins.yawn_core.data_models.checkin_user import CheckinUser
    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
    from src.plugins.yawn_core.data_models.group_feature import GroupFeature
    from src.plugins.yawn_core.data_models.user_feature import UserFeature
    from src.plugins.yawn_core.data_models.user_group import UserGroup
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        delivery,
        greetings,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        text_pilot as pilot_module,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        handle_telegram_chat_prefs,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.private.proactive.greetings import (
        checkin_nudge_text,
    )

    _, _, _, bot = pilot
    scope = _scope(bot.self_id)
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    group_id, native, other = -1011, -980011, -1012
    monkeypatch.setattr(pilot_module, "group_target_for", lambda _bot: native)
    await _db_tables(
        chat,
        BotGroup,
        UserGroup,
        GroupAgentConfig,
        GroupFeature,
        UserFeature,
        AgentPrivacy,
        CheckinRecord,
        CheckinUser,
        AffinityEvent,
    )
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    try:
        async with chat.factory() as db:
            db.add_all(
                [
                    chat.user(user_id=-600, platform="telegram", platform_id="12"),
                    BotGroup(
                        group_id=group_id,
                        platform="telegram",
                        platform_id=str(native),
                        group_name="本群",
                    ),
                    BotGroup(
                        group_id=other,
                        platform="telegram",
                        platform_id=str(native - 1),
                        group_name="另一 Bot 群",
                    ),
                    BotGroup(group_id=abs(native), group_name="QQ 群"),
                ]
            )
            await db.flush()
            for group in (group_id, other, abs(native)):
                db.add(UserGroup(group_id=group, user_id=_STORAGE_ID))
                db.add(GroupAgentConfig(group_id=group, enabled=True))
                db.add(
                    GroupFeature(group_id=group, feature="group_agent", enabled=True)
                )
            await db.commit()
        assert not (await ask("查询我的签到", "checkin", {}))["ok"]
        before = await ask("查询我的签到", "my_status", {"view": "checkin"})
        assert [
            (r["group_name"], r["checked_today"]) for r in before["result"]["groups"]
        ] == [("本群", False)]
        assert not (
            await ask(
                "查询群成员", "my_status", {"view": "board", "group": "另一 Bot 群"}
            )
        )["ok"]
        assert not (await ask("帮我签到", "checkin", {"group": "另一 Bot 群"}))["ok"]
        monkeypatch.setattr(greetings, "get_session", chat.factory)
        target = native
        monkeypatch.setattr(greetings, "group_target_for", lambda _bot: target)
        now = now_beijing().replace(hour=12, minute=0)
        wires = []
        change_target = False

        async def wire(_self: Any, message: Any, *, before_attempt: Any) -> str:
            nonlocal target
            if change_target:
                target = native - 1
            if not await before_attempt():
                raise delivery.TelegramOutboundAuthorizationError
            wires.append((message.target, message.text))
            return "345"

        monkeypatch.setattr(
            delivery.TelegramTextOutbound, "send_guarded_private_text", wire,
        )

        async def nudge(folder: str) -> int:
            root = tmp_path / folder
            root.mkdir()
            assert "已保存" in handle_telegram_chat_prefs(
                root, scope, "/聊天偏好 签到提醒 12:00", 1,
            )
            guard = AsyncMock(return_value=True)
            if folder == "due":
                with monkeypatch.context() as probe:
                    probe.setattr(
                        greetings, "_checkin_status", AsyncMock(return_value=None)
                    )
                    assert not await greetings.dispatch_telegram_private_greetings(
                        root, scope, bot, now, guard,
                    )
            result = await greetings.dispatch_telegram_private_greetings(
                root, scope, bot, now, guard,
            )
            assert await greetings.dispatch_telegram_private_greetings(
                root, scope, bot, now, guard,
            ) == 0
            return result

        assert await nudge("due") == 1
        change_target = True
        assert await nudge("changed") == 0
        change_target = False
        target = native
        assert wires == [(scope.actor.user, checkin_nudge_text(1))]
        signed = await ask("帮我签到", "checkin", {})
        assert await nudge("signed") == 0
        for label, view in (
            ("绑定群", "groups"), ("绑定群签到概况", "overview"),
            ("绑定群签到排名", "board"),
        ):
            data = await ask(f"查看我的{label}", "my_status", {"view": view})
            assert data["ok"] and "本群" in str(data["result"])
            assert "QQ 群" not in str(data) and "另一 Bot 群" not in str(data)
            if view == "board":
                assert data["result"]["your_rank_today"] == 1
                assert data["result"]["today_order"] == [{"name": "你", "rank": 1}]
        assert [row["status"] for row in signed["result"]["results"]] == ["ok"]
        repeat = await ask("帮我签到", "checkin", {})
        assert [row["status"] for row in repeat["result"]["results"]] == ["already"]
        async with chat.factory() as db:
            assert (await db.scalars(select(CheckinRecord.group_id))).all() == [
                group_id
            ]
            db.add(AgentPrivacy(group_id=group_id, user_id=_STORAGE_ID, opted_out=True))
            await db.commit()
        assert await nudge("revoked") == 0
        denied = await ask("查询我的签到", "my_status", {"view": "checkin"})
        assert not denied["ok"]
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_bound_todo_model_uses_exact_request_and_native_clear_confirmation(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import agenda

    _, _, sent, bot = pilot
    own = _scope(bot.self_id)
    matcher, ask, _ = await _client(
        pilot, chat, monkeypatch, tmp_path,
        settings={"YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT": str(tmp_path)},
    )

    async def todo(text: str, **args: Any) -> dict[str, Any]:
        return await ask("用待办工具：" + text, "todos", args)

    try:
        created = await todo(
            "重要 2026-12-25 | 交报告", action="add", due="2026-12-25",
            priority="high", content="交报告",
        )
        assert created["result"] == {"id": 1, "action": "add", "written": True}
        assert (await todo("添加 保留任务", action="add", content="保留任务"))["ok"]
        assert not (await todo("完成 1", action="done", id=2))["ok"]
        assert (await todo("完成 1", action="done", id=1))["ok"]
        assert (await todo("恢复 1", action="undo", id=1))["ok"]
        assert (await todo("完成 1", action="done", id=1))["ok"]
        assert not (
            await todo("全部 最近1条", action="list", include_done=True, limit=2)
        )["ok"]
        listed = await todo("全部 最近1条", action="list", include_done=True, limit=1)
        (entry,) = listed["result"]["todos"]
        assert entry["done"] is False and entry["content"] == "保留任务"
        preview = (await todo("清理已完成", action="clear_done"))["result"]
        assert not preview["written"]
        command = preview["preview"].rsplit("发送：", 1)[1]
        items = agenda.load_telegram_private_agenda(tmp_path, own)
        assert [row.item_id for row in items or ()] == [1, 2]
        assert not (await todo("清理已完成", action="clear_done", id=1))["ok"]

        update = _update(command)
        update["message"]["message_id"] = 100
        await bot.handle_event(Event.parse_event(update))
        assert "已清理 1 条" in sent[-1]["text"]
        remaining = agenda.load_telegram_private_agenda(tmp_path, own)
        assert remaining is not None and len(remaining) == 1
        assert remaining[0].title == "保留任务"
        assert (await todo("删除 2", action="delete", id=2))["ok"]
        assert agenda.load_telegram_private_agenda(tmp_path, own) == ()
    finally:
        matcher.destroy()
