"""Registered private SDK → QQ catalog → scoped task manager, entirely offline."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_configured_tool_contract import _tool_call
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update
from test_telegram_text_pacer_integration import _bot

__all__ = ["chat", "pilot", "platform", "runtime"]

_DATES = "后台计算日期间隔：2028-02-28 到 2028-03-01"


@pytest.mark.asyncio
async def test_registered_private_task_preview_confirm_list_cancel_and_isolation(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent import private_store, private_tasks
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    other = _bot(bot.adapter, "34")
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    for flag in (
        "private_agent_enabled",
        "private_agent_auto_reply",
        "private_agent_tasks_enabled",
    ):
        monkeypatch.setattr(private_agent_config, flag, True)
    monkeypatch.setenv("PRIVATE_AGENT_DATA_DIR", str(tmp_path / "qq"))
    monkeypatch.setattr(private_agent_config, "private_agent_task_daily", 10)
    private_store.update(
        TELEGRAM_ID,
        lambda rec: private_tasks.append_record_task(
            rec, {"title": "QQ only", "status": "queued"}
        ),
    )

    switch = "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS"
    cfg = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": ",".join(
            f"{b.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}" for b in (bot, other)
        ),
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS_ROOT": str(tmp_path),
    }
    clock = datetime(2026, 12, 8, tzinfo=timezone.utc)
    monkeypatch.setattr(boot, "_utc_now", lambda: clock)
    req: dict[str, Any] = {}
    captures: list[dict[str, Any]] = []
    schemas: list[dict[str, Any]] = []
    summarized: list[str] = []
    final_stage_entered = asyncio.Event()
    finish_final_stage = asyncio.Event()

    async def complete(
        messages: list[Any], tools: list[Any], *, tool_choice: str
    ) -> Any:
        assert tool_choice in {"auto", "none"}
        if [tool["function"]["name"] for tool in tools] == ["finish"]:
            scoped_text = messages[1]["content"]
            assert "会议安排在星期四" in scoped_text or "周四开会。" in scoped_text
            assert "QQ only" not in scoped_text
            assert "files" not in tools[0]["function"]["parameters"]["properties"]
            summarized.append(scoped_text)
            answer = (
                "确认周四开会安排。"
                if "【整理提纲 的成果】" in scoped_text
                else "一、周四开会。"
                if "整理提纲" in scoped_text
                else "周四开会。"
            )
            if "【整理提纲 的成果】" in scoped_text:
                final_stage_entered.set()
                await finish_final_stage.wait()
            return ChatCompletionMessage(role="assistant", content=answer)
        if messages[-1]["role"] == "tool":
            captures.append(json.loads(messages[-1]["content"]))
            return ChatCompletionMessage(role="assistant", content="收到。")
        schemas.append({t["function"]["name"]: t["function"] for t in tools})
        return _tool_call("call", "use_tool", req).choices[0].message

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=cfg, complete=complete
    )
    assert matcher is not None
    seq = 40

    async def send(text: str, target: Any = bot, **fields: Any) -> str:
        nonlocal seq
        seq += 1
        packet = _update(text)
        packet["message"].update(message_id=seq, **fields)
        before = len(sent)
        await target.handle_event(Event.parse_event(packet))
        return sent[-1]["text"] if len(sent) > before else ""

    def call(name: str, **args: Any) -> None:
        req.update(tool=name, args=args)

    try:
        call("tasks", action="list")
        await send("我的后台任务有哪些？")
        assert not captures[-1]["ok"] and "tasks" not in schemas[-1]
        cfg[switch] = "1"
        await send("我的后台任务有哪些？")
        assert captures[-1]["ok"], captures[-1]
        assert captures[-1]["result"]["tasks"] == []
        assert (
            "delegate_project" not in schemas[-1] and "delegate_task" not in schemas[-1]
        )

        call("delegate_task", goal="计算日期间隔", brief="模型不能改任务")
        assert "未运行" in await send(_DATES)
        assert not captures[-1]["ok"]
        call("delegate_task", goal="计算日期间隔")
        preview = await send(_DATES)
        assert "预览 t1" in preview and captures[-1]["result"]["needs_confirmation"]
        assert set(schemas[-1]["delegate_task"]["parameters"]["properties"]) == {"goal"}
        confirmation = preview.split("发送：")[1]
        assert confirmation.split()[-1] not in json.dumps(captures)
        call("tasks", action="result", id="t1")
        await send("查看后台任务 t1")
        assert captures[-1]["result"]["state"] == "blocked"
        assert (
            len(set(captures[-1]["result"]) - {"id", "title", "status", "state"}) == 0
        )

        wrong_nonce = confirmation[:-1] + ("a" if confirmation[-1] != "a" else "b")
        assert "没有可确认" in await send(wrong_nonce)
        assert "没有可确认" in await send(confirmation, other)
        await send("查看后台任务 t1", other)
        assert not captures[-1]["ok"]
        await send(confirmation, forward_sender_name="someone else", forward_date=1)
        await send("查看后台任务 t1")
        assert captures[-1]["result"]["state"] == "blocked"
        assert "已排队" in await send(confirmation)
        assert "没有可确认" in await send(confirmation)
        await send("查看后台任务 t1")
        assert captures[-1]["result"]["state"] == "done"
        assert captures[-1]["result"]["summary"] == "相差 2 天。"

        call("delegate_task", goal="计算日期间隔")
        preview = await send(_DATES)
        assert "预览 t2" in preview
        second = preview.split("发送：")[1]
        call("tasks", action="cancel", id="t2")
        await send("取消后台任务 t1")
        assert not captures[-1]["ok"]
        await send("取消后台任务 t2")
        assert captures[-1]["result"]["status"] == "已取消"
        assert "没有可确认" in await send(second)
        call("tasks", action="list")
        await send("查看后台任务")
        assert [
            (row["id"], row["state"]) for row in captures[-1]["result"]["tasks"]
        ] == [("t2", "cancelled"), ("t1", "done")]
        qq = private_tasks.get_task(TELEGRAM_ID, "t1")
        assert qq is not None and qq["status"] == "queued"
        call("delegate_task", goal="计算日期间隔")
        await send("换个任意任务")
        assert not captures[-1]["ok"]
        call("delegate_project", title="任意", goal="任意")
        await send("换个任意任务")
        assert not captures[-1]["ok"]
        call("tasks", action="message", id="t1", text="改目标")
        await send("换个任意任务")
        assert not captures[-1]["ok"]

        call("delegate_task", goal="计算日期间隔")
        preview = await send(_DATES)
        third = preview.split("发送：")[1]
        cfg[switch] = "0"
        await send(third)
        cfg[switch] = "1"
        call("tasks", action="result", id="t3")
        await send("查看后台任务 t3")
        assert captures[-1]["result"]["state"] == "blocked"
        clock += timedelta(minutes=6)
        assert "没有可确认" in await send(third)
        await send("查看后台任务 t3")
        assert captures[-1]["result"]["state"] == "failed"
        call("delegate_task", goal="总结原文")
        preview = await send("后台总结：会议安排在星期四，请提前准备。")
        assert "预览 t4" in preview and not summarized
        fourth = preview.split("发送：")[1]
        assert fourth.split()[-1] not in json.dumps(captures)
        assert "没有可确认" in await send(fourth, other)
        assert not summarized
        assert "已排队" in await send(fourth)
        runners = [
            runner
            for key, runner in private_tasks._running.items()
            if key.endswith(":t4")
        ]
        await asyncio.wait_for(asyncio.gather(*runners), 2)
        call("tasks", action="result", id="t4")
        await send("查看后台任务 t4")
        assert captures[-1]["result"]["summary"] == "周四开会。"
        assert len(summarized) == 1
        assert "没有可确认" in await send(fourth)
        call("delegate_project", goal="整理原文")
        preview = await send("后台整理：会议安排在星期四，请提前准备。")
        assert "预览 t5" in preview and len(summarized) == 1, captures[-1]
        fifth = preview.split("发送：")[1]
        assert "没有可确认" in await send(fifth, other)
        assert "已排队" in await send(fifth)
        runners = [
            runner
            for key, runner in private_tasks._running.items()
            if key.endswith(":t5")
        ]
        await asyncio.wait_for(asyncio.gather(*runners), 2)
        call("tasks", action="result", id="t5")
        await send("查看后台任务 t5")
        assert captures[-1]["result"]["summary"] == "一、周四开会。"
        _, extract, outline = summarized
        assert "会议安排在星期四" in extract
        assert "周四开会。" in outline
        assert "会议安排在星期四" not in outline
        call("delegate_project", goal="整理原文")
        for unapproved in (
            "后台项目：提取要点 → 发送邮件",
            "后台项目：提取要点 → 列待办 → 列待办",
            "后台项目：整理提纲 → 列待办",
        ):
            await send(f"{unapproved}\n会议安排在星期四")
            assert "delegate_project" not in schemas[-1] and not captures[-1]["ok"]
        custom = (
            "后台项目：提取要点 → 整理提纲 → 列待办\n会议安排在星期四，请提前准备。"
        )
        preview = await send(custom)
        assert "预览 t6" in preview and "提取要点 → 整理提纲 → 列待办" in preview
        assert len(summarized) == 3  # noqa: PLR2004 - no worker before confirmation
        sixth = preview.split("发送：")[1]
        assert "没有可确认" in await send(sixth, other)
        call("delegate_project", goal="整理原文")
        await send("后台整理：会议安排在星期四")
        assert not captures[-1]["ok"]  # 3-stage plan consumed three quota units.
        assert "已排队" in await send(sixth)
        runners = [r for k, r in private_tasks._running.items() if k.endswith(":t6")]
        await asyncio.wait_for(final_stage_entered.wait(), 2)
        try:
            call("tasks", action="result", id="t6")
            await send("查看后台任务 t6")
            assert captures[-1]["result"]["state"] == "running"
            assert captures[-1]["result"]["plan"] == "2/3 步"
            assert "details" not in captures[-1]["result"]
        finally:
            finish_final_stage.set()
        await asyncio.wait_for(asyncio.gather(*runners), 2)
        await send("查看后台任务 t6")
        project_result = captures[-1]["result"]
        assert project_result["summary"] == "确认周四开会安排。"
        assert project_result["plan"] == "3/3 步"
        assert "整理提纲：一、周四开会。" in project_result["details"]
        assert "列待办：确认周四开会安排。" in project_result["details"]
        assert "会议安排在星期四" not in summarized[-1]
        assert "【整理提纲 的成果】" in summarized[-1]
        assert "【提取要点 的成果】" not in summarized[-1]
        call("tasks", action="result", id="t6")
        await send("查看后台任务 t6", other)
        assert not captures[-1]["ok"]
        monkeypatch.setattr(private_agent_config, "private_agent_tasks_enabled", False)
        await send("查看后台任务 t3")
        assert not captures[-1]["ok"] and "tasks" not in schemas[-1]
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_original_runner_is_cancellable_without_crossing_users_or_remaps(
    platform: Any, tmp_path: Path
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent import private_tasks
    from src.plugins.yawn_core.yawn_agent.private_tools import PrivateToolContext
    from src.plugins.yawn_core.yawn_agent.telegram_private_agent_identity import (
        TelegramPrivateAgentIdentity,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_background_tasks import (
        DateTaskInbox,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_history import (
        TelegramTextHistoryKey,
    )

    assert platform is not None
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)

    def owner(native: int, canonical: int) -> TelegramTextHistoryKey:
        user = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(native))
        return TelegramTextHistoryKey(12, TelegramPrivateAgentIdentity(user, canonical))

    async def allowed() -> bool:
        return True

    key = owner(1000, -4)
    box = DateTaskInbox(tmp_path, key, 11, _DATES, now, allowed)
    ctx = PrivateToolContext(session=None, bot_id=12, user_id=-4, groups=[], now=now)
    assert (await box.propose({"goal": "计算日期间隔"}, ctx))["needs_confirmation"]
    assert box.preview
    confirmation = box.preview.split("发送：")[1]
    for alternate in (owner(1001, -4), owner(1000, -5)):
        wrong = replace(box, key=alternate, source=12, text=confirmation)
        assert "没有可确认" in await wrong.confirm()
        assert await wrong.manage({"action": "list"}, ctx) == {"tasks": []}

    entered = asyncio.Event()
    release = asyncio.Event()
    checks = 0

    async def hold_runner() -> bool:
        nonlocal checks
        checks += 1
        if checks > 1:
            entered.set()
            await release.wait()
        return True

    confirmed = replace(box, source=13, text=confirmation, current=hold_runner)
    assert "已排队" in await confirmed.confirm()
    await asyncio.wait_for(entered.wait(), 2)
    assert private_tasks.runner_active(box.runner_key("t1"))
    cancel = replace(box, source=14, text="取消后台任务 t1")
    assert (await cancel.manage({"action": "cancel", "id": "t1"}, ctx))[
        "status"
    ] == "已取消"
    release.set()
    await asyncio.sleep(0)
    assert not private_tasks.runner_active(box.runner_key("t1"))
    assert (await box.manage({"action": "result", "id": "t1"}, ctx))[
        "state"
    ] == "cancelled"
