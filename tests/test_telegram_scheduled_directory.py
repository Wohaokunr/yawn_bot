"""Confirmed directory grants through the TG matcher and original QQ scheduler."""

from __future__ import annotations

import json
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_reminder_create import _event
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _NOW, chat, pilot, platform, runtime

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]

_FOLDER = "out/报告/"
_PATH = {"action": "list", "prefix": _FOLDER}
_SUMMARY = "该目录包含归档.bin。"
_COMMAND = (
    "/提醒 到点委派[computer] 清点 | 一次 2026-12-06 08:20 | "
    '{"action":"list","prefix":"out/报告/"}'
)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["done", "wrong", "revoked", "wire"])
async def test_confirm_fire_and_receipt(  # noqa: C901, PLR0915
    pilot: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        delivery,
        reminders,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        computer as private_computer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
    monkeypatch.setattr(reminders, "_scheduled_agent_enabled", lambda: True)
    own = _scope(bot.self_id)
    read = partial(
        reminders.read_telegram_private_record,
        tmp_path,
        own,
        reminders.TelegramPrivateRecord.REMINDERS,
    )
    enabled = True
    root = lambda: tmp_path  # noqa: E731 - live settings port
    no_draft_model = AsyncMock(
        side_effect=AssertionError("native creation is model-free")
    )
    handler = build(no_draft_model, reminders_root=root)
    monkeypatch.setattr(handler, "_tasks_root", root)
    monkeypatch.setattr(handler, "_sandbox_tools_enabled", lambda _: enabled)
    matcher = register_private_text_pilot(handler, clock=lambda: _NOW)
    try:
        await bot.handle_event(_event(_COMMAND, 20))
        preview = sent[-1]["text"]
        assert preview.startswith("尚未保存") and _FOLDER in preview and read() is None
        confirm = preview.split("完整命令：\n")[1]
        enabled = False
        await bot.handle_event(_event(confirm, 21))
        assert "未开启工作区" in sent[-1]["text"] and read() is None
        enabled = True
        await bot.handle_event(_event(confirm, 22))
        assert (
            sent[-1]["text"].startswith("已安排到点委派")
            and _FOLDER in sent[-1]["text"]
        )
        saved = read()
        assert saved is not None
        (row,) = saved["reminders"]
        assert row["telegram_worker_directory"] == _FOLDER
        assert row["telegram_worker_tools"] == ["computer_directory"]
        assert _FOLDER not in row["content"]
        await bot.handle_event(_event(confirm.replace(_FOLDER, "inbox/"), 23))
        assert "未更新任何目录授权" in sent[-1]["text"]
        await bot.handle_event(
            _event('/提醒 Agent {"action":"edit","ref":"p1","content":"inbox/"}', 24)
        )
        assert "不能直接改" in sent[-1]["text"]
        saved = read()
        assert saved is not None
        assert saved["reminders"][0]["telegram_worker_directory"] == _FOLDER
    finally:
        matcher.destroy()
    no_draft_model.assert_not_called()

    # Keep the original computer executor; replace only its isolated runner.
    async def files(workspace: str, *, prefix: str, limit: int) -> Any:
        nonlocal enabled
        assert workspace == private_computer.telegram_inbox_scope(own)
        assert prefix == _FOLDER and limit == 40  # noqa: PLR2004
        if scenario == "revoked":
            enabled = False
        return {
            "total": 2,
            "items": [
                {"path": "out/报告/归档.bin", "size": 37},
                {"path": "out/报告草稿/不应透露.txt", "size": 8},
            ],
        }

    listed = AsyncMock(side_effect=files)
    monkeypatch.setattr(private_computer.SandboxClient, "list_files", listed)
    monkeypatch.setattr(private_computer, "_ensure_open", lambda: None)
    monkeypatch.setattr(
        private_computer, "computer_status", AsyncMock(return_value=(True, ""))
    )

    async def complete(messages: Any, tools: Any, **_kwargs: Any) -> Any:
        offered = {t["function"]["name"]: t["function"] for t in tools}
        assert not {
            "web_search",
            "run_code",
            "computer_do",
            "computer_kits",
        }.intersection(offered)
        assert offered["computer_files"]["parameters"]["properties"]["prefix"][
            "enum"
        ] == [_FOLDER]
        assert "不应透露" not in str(messages)
        if messages[-1]["role"] == "tool":
            payload = json.loads(messages[-1]["content"])
            assert payload["ok"] is (scenario != "wrong")
            if scenario != "wrong":
                assert payload["result"]["files"][0]["name"] == "归档.bin"
            return ChatCompletionMessage(role="assistant", content=_SUMMARY)
        args = {"action": "list", "prefix": "out/"} if scenario == "wrong" else _PATH
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "ls",
                        "type": "function",
                        "function": {
                            "name": "computer_files",
                            "arguments": json.dumps(args),
                        },
                    }
                ],
            }
        )

    delivered = []

    async def wire(_self: Any, message: Any, *, before_attempt: Any) -> str:
        nonlocal enabled
        if scenario == "wire":
            enabled = False
        if not await before_attempt():
            raise delivery.TelegramOutboundAuthorizationError
        assert message.target == own.actor.user
        delivered.append(message.text)
        return "121"

    monkeypatch.setattr(
        delivery.TelegramTextOutbound, "send_guarded_private_text", wire
    )
    dispatch = partial(
        reminders.dispatch_telegram_private_reminders,
        tmp_path,
        own,
        bot,
        datetime.fromisoformat("2026-12-06 08:20"),
        AsyncMock(return_value=True),
        complete=complete,
        tasks_root=root,
        workspace_enabled=lambda: enabled,
    )
    assert await dispatch() == int(scenario != "wire")
    assert await dispatch() == 0
    assert listed.await_count == int(scenario != "wrong")
    history = reminders.handle_telegram_private_reminder(
        tmp_path,
        own,
        '/提醒 Agent {"action":"history","ref":"p1"}',
        25,
        _NOW,
    )
    if scenario == "done":
        assert delivered == [_SUMMARY] and "已替他办" in history
    elif scenario == "wire":
        assert not delivered and "未确认送达" in history
    else:
        assert delivered == ["⏰ 到点了：定时目录清单：清点"]
        assert "没办成，改发了提醒" in history
    assert "归档" not in history and _FOLDER not in history
