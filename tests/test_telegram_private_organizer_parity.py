"""Compare the original QQ organizer with the same user's real TG private tool turns."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import partial
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from test_telegram_private_personal_tools import _client
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import chat, pilot, platform, runtime

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]

_NOW = datetime(2026, 12, 7, 16, 21, tzinfo=timezone.utc)
_LOCAL = _NOW.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)


@pytest.mark.asyncio
async def test_notebook_search_limit_and_directory_are_separately_owner_bound(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.yawn_agent import private_organizer as qq
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_handoff_tools import (
        is_handoff_tool_request,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_notes import run_scoped_notes
    from src.plugins.yawn_core.yawn_agent.telegram_private_worker_tools import (
        bind_scoped_worker_notes,
    )

    monkeypatch.setattr(boot, "_utc_now", lambda: _NOW)
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    book: dict[str, Any] = {"notes": [], "next_id": 1}
    term = "桂花"
    content = "桂花\n\t两枝"
    args = {"action": "search", "keyword": term, "tag": "园艺", "limit": 1}
    narrow = "搜索我的笔记【园艺】 最近1条：桂花"
    full = "附上笔记总数和全部标签：" + narrow
    try:
        run_scoped_notes(
            tmp_path,
            _scope("13"),
            {
                "action": "add",
                "content": term,
                "tag": "其他机器人",
            },
            _NOW,
            1,
        )
        for text, tag in ((content, "园艺"), ("桂花糖", "园艺"), ("彩铅", "美术")):
            new = {"action": "add", "content": text, "tag": tag}
            saved = await ask(f"保存我的笔记【{tag}】：{text}", "notes", new)
            assert saved["result"] == qq.notes_for_record(book, new, _LOCAL)
        assert not (await ask(full, "notes", dict(args, limit=2)))["ok"]
        expected = qq.notes_for_record(book, args, _LOCAL)
        assert (expected["matched"], expected["total"]) == (2, 3)
        assert (await ask(full, "notes", args))["result"] == expected
        assert (await ask(narrow, "notes", args))["result"] == {
            key: expected[key] for key in ("notes", "matched")
        }
        assert not is_handoff_tool_request(full)
        assert not is_handoff_tool_request(narrow)
        worker = bind_scoped_worker_notes(
            tmp_path,
            _scope("12"),
            keyword=term,
            now=_NOW,
            current=AsyncMock(return_value=True),
        )
        granted = await worker.execute({"action": "search", "keyword": term})
        assert set(granted["result"]) == {"notes", "matched"} and "美术" not in str(
            granted
        )
        mood = {"action": "log", "score": 4, "note": "散步\n心情好多了"}
        history = {"action": "history", "days": 3}
        moods: dict[str, Any] = {"moods": []}
        assert (await ask("记录我的心情 4 分：" + str(mood["note"]), "mood", mood))[
            "result"
        ] == qq.mood_for_record(moods, mood, _LOCAL)
        assert (await ask("查看我的最近3天心情记录", "mood", history))[
            "result"
        ] == qq.mood_for_record(moods, history, _LOCAL)
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_combined_prefs_are_atomic_and_keep_private_opt_ins(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.yawn_agent.private_organizer import set_chat_prefs
    from src.plugins.yawn_core.yawn_agent.telegram_private_profile import (
        TelegramPrivateProfile,
        TelegramPrivateRecord,
        handle_telegram_chat_prefs,
        provision_telegram_private_profile,
        read_telegram_private_record,
        update_telegram_reply_length,
    )

    key = _scope("12")
    assert provision_telegram_private_profile(
        tmp_path,
        key,
        TelegramPrivateProfile(
            {},
            {"morning_greeting": "05:00", "untouched": "legacy"},
        ),
    )
    other = _scope("13")
    assert provision_telegram_private_profile(
        tmp_path,
        other,
        TelegramPrivateProfile(
            {},
            {"call_me": "其他机器人"},
        ),
    )
    read = partial(
        read_telegram_private_record, tmp_path, key, TelegramPrivateRecord.PROFILE
    )
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    text = (
        "附上全部偏好：设置我的聊天偏好：组合 表情 多用；回复长度 详细；"
        "免打扰 22:00-07:00；签到提醒 08:30；生日 12-01；称呼 小葵；主动消息 关闭"
    )
    args = {
        "emoji": "lots",
        "reply_length": "long",
        "quiet_start": "22:00",
        "quiet_end": "07:00",
        "checkin_nudge": "08:30",
        "birthday": "12-01",
        "call_me": "小葵",
        "proactive": False,
    }
    prefs: dict[str, Any] = {}
    try:
        before = read()
        for wrong in (
            {"action": "set", "emoji": "lots"},
            {"action": "set", **args, "proactive": True},
        ):
            assert not (await ask(text, "chat_prefs", wrong))["ok"]
        assert read() == before
        result = await ask(text, "chat_prefs", {"action": "set", **args})
        assert result["result"] == set_chat_prefs(prefs, args)
        saved = read()
        assert saved and saved["preferences"]["untouched"] == "legacy"
        assert saved["greeting_prefs"] == {
            "birthday": "12-01",
            "checkin_nudge": "08:30",
        }
        assert result["result"]["prefs"]["morning_greeting"] is None
        assert saved["reply_length_request_id"] == saved["chat_prefs_request_id"]
        mid = saved["reply_length_request_id"]
        assert "过时" in update_telegram_reply_length(
            tmp_path, key, "/回复长度 简短", mid
        )
        assert "过时" in handle_telegram_chat_prefs(
            tmp_path, key, "/聊天偏好 表情 不用", mid
        )
        invalid = "设置我的聊天偏好：组合 表情 不用；生日 14-32"
        assert not (
            await ask(
                invalid,
                "chat_prefs",
                {"action": "set", "emoji": "none", "birthday": "14-32"},
            )
        )["ok"]
        dupe = "/聊天偏好 组合 主动消息 开启；主动提议 关闭"
        assert "用法" in handle_telegram_chat_prefs(tmp_path, key, dupe, mid + 1)
        assert read() == saved
        native = "/聊天偏好 组合 免打扰开始 23:15；早安 09:30"
        assert "已保存" in handle_telegram_chat_prefs(tmp_path, key, native, mid + 2)
        set_chat_prefs(prefs, {"quiet_start": "23:15", "morning_greeting": "09:30"})
        got = (await ask("查看我的聊天偏好", "chat_prefs", {"action": "get"}))["result"]
        assert (
            got["quiet_hours"] == "23:15-07:00" and got["morning_greeting"] == "09:30"
        )
        untouched = read_telegram_private_record(
            tmp_path, other, TelegramPrivateRecord.PROFILE
        )
        assert untouched and untouched["preferences"] == {"call_me": "其他机器人"}
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_completion_stamp_matches_qq_without_legacy_guess(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.yawn_agent import private_organizer as qq
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
        update_telegram_tasks,
    )

    key = _scope("12")
    clock = [_NOW]
    monkeypatch.setattr(boot, "_utc_now", lambda: clock[0])
    assert provision_telegram_private_agenda(
        tmp_path,
        key,
        (
            TelegramAgendaItem(
                1,
                "task",
                "旧已完成项",
                None,
                done=True,
            ),
        ),
    )
    record: dict[str, Any] = {
        "next_id": 2,
        "todos": [
            {"id": 1, "content": "旧已完成项", "done": True, "priority": "normal"},
        ],
    }
    matcher, ask, _ = await _client(
        pilot,
        chat,
        monkeypatch,
        tmp_path,
        settings={
            "YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT": str(tmp_path),
        },
    )

    async def run(native: str, args: dict[str, Any]) -> dict[str, Any]:
        received = await ask("附上待办变更结果：用待办工具：" + native, "todos", args)
        expected = qq.todos_for_record(
            record, args, clock[0].astimezone(ZoneInfo("Asia/Shanghai"))
        )
        assert received["ok"] and received["result"] == expected
        return received["result"]

    try:
        await run("添加 两行\n同一项", {"action": "add", "content": "两行\n同一项"})
        first = await run("完成 2", {"action": "done", "id": 2})
        assert first["todo"]["done_at"] == "2026-12-08 00:21"
        listing = {"action": "list", "include_done": True, "limit": 30}
        view = await run("全部 最近30条", listing)
        assert "done_at" not in view["todos"][0]
        native = partial(update_telegram_tasks, tmp_path, key, _NOW)
        assert "完成于 2026-12-08 00:21 北京时间" in native("/待办 已完成")
        clock[0] += timedelta(minutes=3)
        assert (await run("完成 2", {"action": "done", "id": 2}))["todo"][
            "done_at"
        ] == "2026-12-08 00:24"
        await run("恢复 2", {"action": "undo", "id": 2})
        view = await run("全部 最近30条", listing)
        assert all("done_at" not in row for row in view["todos"])
        assert "完成于" not in native("/待办 全部")
        await run("删除 2", {"action": "delete", "id": 2})
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_owner_literal_args_use_original_schema_not_another_tool_or_scope(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import json

    from src.plugins.yawn_core.yawn_agent.private_tools import TOOLS_BY_NAME
    from src.plugins.yawn_core.yawn_agent.telegram_organizer_args import _FIELDS
    from src.plugins.yawn_core.yawn_agent.telegram_private_handoff_tools import (
        is_handoff_tool_request,
    )

    assert set(_FIELDS) == {"notes", "todos", "mood", "chat_prefs"}
    for name, by_action in _FIELDS.items():
        schema = TOOLS_BY_NAME[name].properties
        assert set(by_action) == set(schema["action"]["enum"])
        assert {"action"}.union(*by_action.values()) == set(schema)

    matcher, ask, _ = await _client(
        pilot,
        chat,
        monkeypatch,
        tmp_path,
        settings={
            "YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT": str(tmp_path),
        },
    )

    def command(name: str, args: dict[str, Any]) -> str:
        return f"用原工具 {name}：" + json.dumps(args, ensure_ascii=False)

    async def use(name: str, args: dict[str, Any], prefix: str = "") -> dict[str, Any]:
        return await ask(prefix + command(name, args), name, args)

    try:
        note = {"action": "add", "content": "摘抄：茶", "tag": "《图书【上】》"}
        assert not is_handoff_tool_request(command("notes", note))
        assert (await use("notes", note))["result"]["saved"]["tag"] == note["tag"]
        listing = {"action": "list", "keyword": "茶", "tag": note["tag"], "limit": 1}
        result = (await use("notes", listing, "附上笔记总数和全部标签："))["result"]
        assert (result["total"], result["matched"], result["tags"]) == (
            1,
            1,
            [note["tag"]],
        )
        assert not (
            await ask(command("notes", listing), "notes", dict(listing, limit=2))
        )["ok"]
        for raw in (
            '{"action":"delete","id":1,"id":2}',
            '{"action":"delete","id":"1"}',
            '{"action":"delete","id":1,"scope":"other"}',
        ):
            assert not (
                await ask(
                    "用原工具 notes：" + raw, "notes", {"action": "delete", "id": 1}
                )
            )["ok"]
        todo = {
            "action": "add",
            "priority": "high",
            "content": "2026-12-08 | 这是标题，不是截止时间",
        }
        change = (await use("todos", todo, "附上待办变更结果："))["result"]
        assert (
            change["added"]["content"] == todo["content"]
            and "due" not in change["added"]
        )
        await use("todos", {"action": "done", "id": 1})
        preview = (await use("todos", {"action": "clear_done"}))["result"]
        assert not preview["written"] and "确认清理" in preview["preview"]
        assert (await use("mood", {"action": "history", "days": 90}))["result"]["empty"]
        pref = {"action": "set", "call_me": "默认", "emoji": "none", "proactive": False}
        assert (await use("chat_prefs", pref, "附上全部偏好："))["result"]["prefs"][
            "call_me"
        ] == "默认"
        assert not (
            await use("chat_prefs", {"action": "set", "call_me": "13412345678"})
        )["ok"]
        assert (await use("chat_prefs", {"action": "get"}))["result"][
            "call_me"
        ] == "默认"
    finally:
        matcher.destroy()
