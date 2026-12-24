"""Registered private SDK → QQ catalog → scoped task manager, entirely offline."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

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


def _project_message(members: list[dict[str, Any]]) -> str:
    return f"后台项目：{json.dumps(members, ensure_ascii=False)}\n原文：猫睡在窗口"


def _dag_worker_response(text: str) -> str | None:
    if "复核换算成果" in text:
        assert "12000 米" in text and "12 公里" not in text
        return "核对：12000 米"
    if "找出猫的所在地" in text:
        assert "原文：猫睡在窗口" in text
        return "位置在窗口"
    if "找出猫正在做什么" in text:
        assert "原文：猫睡在窗口" in text
        return "猫在睡觉"
    if "写一句合并描述" in text:
        assert "位置在窗口" in text and "猫在睡觉" in text
        assert "原文：猫睡在窗口" not in text
        return "猫在窗口睡觉"
    return None


def _toolbox_worker_response(messages: list[Any], tools: list[Any]) -> Any:
    assert "12 公里" in messages[1]["content"]
    scoped_tool = tools[0]["function"]["parameters"]["properties"]["op"]
    assert "fortune" not in scoped_tool["enum"]
    if messages[-1]["role"] == "tool":
        denied, fortune, actual = (json.loads(row["content"]) for row in messages[-3:])
        assert not denied["ok"] and not fortune["ok"]
        assert actual["ok"] and actual["result"]["result"] == 12_000  # noqa: PLR2004
        return ChatCompletionMessage(role="assistant", content="12000 米")
    attempts = [
        ("web", "web_search", {"query": "no network"}),
        ("fortune", "toolbox", {"op": "fortune"}),
        ("convert", "toolbox", {
            "op": "convert", "value": 12, "from_unit": "km", "to_unit": "m",
        }),
    ]
    return ChatCompletionMessage.model_validate({
        "role": "assistant",
        "tool_calls": [
            {"id": call_id, "type": "function", "function": {
                "name": name, "arguments": json.dumps(args),
            }}
            for call_id, name, args in attempts
        ],
    })


def _schedule_worker_response(messages: list[Any], tools: list[Any]) -> Any:
    params = tools[0]["function"]["parameters"]["properties"]
    assert params["action"]["enum"] == ["preview"]
    assert "group" not in params and "content" not in params
    assert "12000 米" in messages[1]["content"]
    if messages[-1]["role"] == "tool":
        denied, preview = (json.loads(row["content"]) for row in messages[-2:])
        assert not denied["ok"]
        assert preview["ok"] and preview["result"]["preview"]
        assert preview["result"]["timezone"] == "Asia/Shanghai"
        assert "未设置提醒" in preview["result"]["note"]
        return ChatCompletionMessage(role="assistant", content="核对：12000 米")
    return ChatCompletionMessage.model_validate({
        "role": "assistant",
        "tool_calls": [
            {"id": action, "type": "function", "function": {
                "name": "schedules", "arguments": json.dumps({
                    "action": action, "in_minutes": 15,
                }),
            }}
            for action in ("add", "preview")
        ],
    })


@pytest.mark.usefixtures("platform")
def test_legacy_utc_quota_carries_used_units_when_the_calendars_differ() -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )

    now = datetime(2026, 12, 8, 16, 1, tzinfo=timezone.utc)
    record = {"day": "2026-12-08", "used": 3}
    flags = background_tasks._migrate_task_quota(record, now=now)
    assert flags == {"task_day": "2026-12-09", "task_used": 3}
    assert record == {"flags": flags, "quota_calendar": "beijing"}


@pytest.mark.asyncio
async def test_registered_private_task_preview_confirm_list_cancel_and_isolation(  # noqa: C901, PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        store as private_store,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        tasks as private_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        tools as private_tools,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    dispatch = AsyncMock(wraps=private_tools._task_tool)
    monkeypatch.setattr(private_tools, "_task_tool", dispatch)
    original_create = private_tasks.create_project_record

    def out_of_order(record: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        project = original_create(record, **kwargs)
        record["tasks"].reverse()  # Persisted row order must not schedule workers.
        return project

    create_project = MagicMock(side_effect=out_of_order)
    monkeypatch.setattr(private_tasks, "create_project_record", create_project)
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
        offered = [
            tool["function"]["name"] for tool in tools
            if tool["function"]["name"] != "report_progress"
        ]
        bound_workers = {
            ("toolbox", "finish"): _toolbox_worker_response,
            ("schedules", "finish"): _schedule_worker_response,
            ("schedules", "toolbox", "finish"): _schedule_worker_response,
        }
        bound_names = tuple(name for name in offered if name != "ask_user")
        if worker_response := bound_workers.get(bound_names):
            return worker_response(messages, tools)
        if offered in (["finish"], ["finish", "ask_user"]):
            scoped_text = messages[1]["content"]
            if "把这段翻译成英文" in scoped_text:
                assert "小猫在窗旁睡觉" in scoped_text
                assert "QQ only" not in scoped_text
                assert "files" not in tools[0]["function"]["parameters"]["properties"]
                summarized.append(scoped_text)
                return ChatCompletionMessage(
                    role="assistant", content="The kitten is sleeping by the window."
                )
            if dag := _dag_worker_response(scoped_text):
                return ChatCompletionMessage(role="assistant", content=dag)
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
        dispatched = dispatch.await_args
        assert dispatched is not None
        kind, args, ctx = dispatched.args
        assert (kind, args) == ("delegate_task", {"goal": "计算日期间隔"})
        assert ctx.delegated == 1 and ctx.tool_view is not None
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
        assert "预览 t6" in preview and "列待办（依赖：整理提纲）" in preview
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
        assert create_project.call_count == 2  # noqa: PLR2004 - two confirmed runs
        (plan_record,) = create_project.call_args.args
        last, middle, first = plan_record["tasks"]
        assert first["project"] == middle["project"] == last["project"]
        assert middle["depends_on"] == [first["id"]]
        assert last["depends_on"] == [middle["id"]]
        assert all(stage["toolsets"] == [] for stage in plan_record["tasks"])
        call("tasks", action="result", id="t6")
        await send("查看后台任务 t6", other)
        assert not captures[-1]["ok"]

        # A goal supplied by the user is not restricted to the old preset list.
        before = len(summarized)
        text = "后台把这段翻译成英文：小猫在窗旁睡觉。"
        call("delegate_task", goal="改成另一件事")
        await send(text, other)
        assert not captures[-1]["ok"] and len(summarized) == before
        call("delegate_task", goal="把这段翻译成英文")
        preview = await send(text, other)
        assert "把这段翻译成英文" in preview and len(summarized) == before
        confirm = preview.split("发送：")[1]
        assert "没有可确认" in await send(confirm)
        assert "已排队" in await send(confirm, other)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        translation_id = confirm.split()[1]
        call("tasks", action="result", id=translation_id)
        await send(f"查看后台任务 {translation_id}", other)
        assert (
            captures[-1]["result"]["summary"] == "The kitten is sleeping by the window."
        )
        assert len(summarized) == before + 1

        members = [
            {"name": "位置", "goal": "找出猫的所在地"},
            {"name": "动作", "goal": "找出猫正在做什么"},
            {"name": "合并", "goal": "写一句合并描述", "depends_on": ["位置", "动作"]},
        ]
        call("delegate_project", goal="整理原文")
        forbidden = [{**members[0], "tools": ["web"]}, *members[1:]]
        await send(_project_message(forbidden), other)
        assert not captures[-1]["ok"]
        cyclic = [{**members[0], "depends_on": ["合并"]}, *members[1:]]
        await send(_project_message(cyclic), other)
        assert not captures[-1]["ok"]
        preview = await send(_project_message(members), other)
        assert "合并（依赖：位置、动作）：写一句合并描述" in preview
        confirm = preview.split("发送：")[1]
        assert "没有可确认" in await send(confirm)
        assert "已排队" in await send(confirm, other)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        dag_id = confirm.split()[1]
        call("tasks", action="result", id=dag_id)
        await send(f"查看后台任务 {dag_id}", other)
        assert captures[-1]["result"]["summary"] == "猫在窗口睡觉"
        assert captures[-1]["result"]["plan"] == "3/3 步"

        # The user, not the model, grants this one member the existing toolbox.
        tool_project = [
            {"name": "换算", "goal": "把公里换算成米", "tools": ["toolbox"]},
            {
                "name": "复核", "goal": "复核换算成果并预览十五分钟后的时间",
                "depends_on": ["换算"], "tools": ["schedules"],
            },
        ]
        call("delegate_project", goal="整理原文")
        preview = await send(
            _project_message(tool_project).replace("猫睡在窗口", "12 公里"), other
        )
        assert "换算（输入：本条原文；可用本地小工具箱）" in preview
        assert "复核（依赖：换算；可用定时时间预览）" in preview
        confirm = preview.split("发送：")[1]
        assert "没有可确认" in await send(confirm)
        assert "已排队" in await send(confirm, other)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        tool_id = confirm.split()[1]
        call("tasks", action="result", id=tool_id)
        await send(f"查看后台任务 {tool_id}", other)
        assert captures[-1]["result"]["summary"] == "核对：12000 米"

        goal = "换算为米"
        call("delegate_task", goal=goal, tools=["toolbox"])
        await send("后台换算为米：12 公里", other)
        assert not captures[-1]["ok"]  # The model cannot add its own tool.
        assert "tools" not in schemas[-1]["delegate_task"]["parameters"]["properties"]
        text = "后台用小工具箱 换算为米：12 公里"
        call("delegate_task", goal=goal, tools=["computer"])
        assert "要运行" not in await send(text, other)
        call("delegate_task", goal=goal, tools=["toolbox"])
        preview = await send(text, other)
        assert "原小工具箱" in preview and "不联网" in preview
        confirm = preview.split("发送：")[1]
        assert "没有可确认" in await send(confirm)
        assert "已排队" in await send(confirm, other)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        single_tool_id = confirm.split()[1]
        call("tasks", action="result", id=single_tool_id)
        await send(f"查看后台任务 {single_tool_id}", other)
        assert captures[-1]["result"]["summary"] == "12000 米"

        monkeypatch.setattr(private_agent_config, "private_agent_task_daily", 20)
        goal = "复核换算并预览时间"
        text = f"后台用工具[toolbox,schedules] {goal}：已有结果 12000 米"
        call("delegate_task", goal=goal, tools=["schedules", "computer"])
        assert "要运行" not in await send(text, other)
        call("delegate_task", goal=goal, tools=["toolbox", "schedules"])
        preview = await send(text, other)
        assert "定时时间预览" in preview and "小工具箱" in preview
        assert "不联网" in preview
        confirm = preview.split("发送：")[1]
        assert "已排队" in await send(confirm, other)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        combined_id = confirm.split()[1]
        assert "核对：12000 米" in await send(f"/后台任务 结果 {combined_id}", other)
        invalid = f"/后台任务 预览 后台用工具[computer] {goal}：已有结果 12000 米"
        assert "用法" in await send(invalid, other)

        monkeypatch.setattr(private_agent_config, "private_agent_tasks_enabled", False)
        await send("查看后台任务 t3")
        assert not captures[-1]["ok"] and "tasks" not in schemas[-1]
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_original_runner_is_cancellable_without_crossing_users_or_remaps(
    platform: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.private.tools import PrivateToolContext

    assert platform is not None
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)

    def owner(native: int, canonical: int) -> TelegramTextHistoryKey:
        user = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(native))
        return TelegramTextHistoryKey(
            12, agent_identity.TelegramPrivateAgentIdentity(user, canonical)
        )

    async def allowed() -> bool:
        return True

    key = owner(1000, -4)
    box = background_tasks.DateTaskInbox(tmp_path, key, 11, _DATES, now, allowed)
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

    monkeypatch.setattr(
        private_tasks.private_agent_config, "private_agent_task_slots", 1
    )
    confirmed = replace(box, source=13, text=confirmation, current=hold_runner)
    # QQ and Telegram share global capacity, but not the actor slot or task records.
    async with private_tasks.worker_slots(1000):
        assert "已排队" in await confirmed.confirm()
        await asyncio.sleep(0)
        assert not entered.is_set()
        assert (await box.manage({"action": "result", "id": "t1"}, ctx))[
            "state"
        ] == "queued"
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


@pytest.mark.asyncio
async def test_task_commands_use_qq_storage_and_authorize_confirmation_without_model(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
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
    clock = datetime(2026, 12, 8, tzinfo=timezone.utc)
    monkeypatch.setattr(boot, "_utc_now", lambda: clock)
    monkeypatch.setattr(private_agent_config, "private_agent_task_daily", 3)
    record_scope = _scope(bot.self_id)
    update_telegram_background_tasks(
        tmp_path, record_scope,
        lambda record: record.update(day="2026-12-08", used=1),
    )
    model = AsyncMock(side_effect=AssertionError("literal task command is model-free"))
    cfg = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": ",".join(
            f"{b.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}" for b in (bot, other)
        ),
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS_ROOT": str(tmp_path),
    }
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=cfg, complete=model
    )
    assert matcher is not None

    async def send(text: str, mid: int, target: Any = bot) -> str:
        update = _update(text)
        update["message"]["message_id"] = mid
        await target.handle_event(Event.parse_event(update))
        return sent[-1]["text"]

    try:
        preview = await send(f"/后台任务 预览 {_DATES}", 51)
        assert "预览 t1" in preview
        command = preview.split("发送：")[1]
        assert await send("/后台任务 列表", 52, other) == "没有后台任务。"
        assert "没有可确认" in await send(command, 53, other)
        assert "已排队" in await send(command, 54)
        runners = [r for k, r in private_tasks._running.items() if k.endswith(":t1")]
        if runners:
            await asyncio.wait_for(asyncio.gather(*runners), 2)
        assert "相差 2 天" in await send("/后台任务 结果 t1", 55)
        preview = await send(f"/后台任务 预览 {_DATES}", 56)
        assert "预览 t2" in preview
        assert "已取消任务 t2" in await send("/后台任务 取消 t2", 57)
        assert "没有可确认" in await send(preview.split("发送：")[1], 58)
        assert "用完了（3 个）" in await send(f"/后台任务 预览 {_DATES}", 59)
        snapshot = update_telegram_background_tasks(tmp_path, record_scope, dict)
        assert "day" not in snapshot and "used" not in snapshot
        assert snapshot["flags"] == {"task_day": "2026-12-08", "task_used": 3}
        # The registered adapter writes the original task fields. Raw source,
        # replies and media do not get persisted as a QQ worker brief.
        stored = snapshot["tasks"][0]
        assert stored["goal"] == "计算日期间隔" and stored["brief"] == ""
        assert stored["toolsets"] == [] and not stored["save_to_notes"]
        assert stored["created_at"] == "2026-12-08 08:00:00"
        assert "token" not in stored
        assert "预览 t1" in await send(f"/后台任务 预览 {_DATES}", 60, other)

        # Simulate a saved task with no runner after process interruption.
        def seed_interrupted(record: dict[str, Any]) -> None:
            submitted = record["tasks"][0]
            private_tasks.append_record_task(
                record, {**submitted, "status": "queued", "finished_at": None}
            )

        update_telegram_background_tasks(tmp_path, record_scope, seed_interrupted)
        assert "没有这个任务" in await send("/后台任务 结果 t3", 61, other)
        found = update_telegram_background_tasks(tmp_path, record_scope, dict)
        assert found["tasks"][-1]["status"] == "queued"
        assert "没做成" in await send("/后台任务 结果 t3", 62)
        found = update_telegram_background_tasks(tmp_path, record_scope, dict)
        recovered = found["tasks"][-1]
        assert recovered["id"] == "t3"
        assert recovered["status"] == recovered["reported_state"] == "failed"
        assert recovered["error"] == "后台任务已中断，未自动重跑"
        assert recovered["finished_at"] == "2026-12-08 08:00:00"

        # QQ and Telegram both reset at Beijing midnight, not UTC midnight.
        clock += timedelta(hours=15, minutes=59)
        assert "用完了（3 个）" in await send(f"/后台任务 预览 {_DATES}", 63)
        clock += timedelta(minutes=2)
        assert "预览 t4" in await send(f"/后台任务 预览 {_DATES}", 64)
        found = update_telegram_background_tasks(tmp_path, record_scope, dict)
        assert found["flags"] == {"task_day": "2026-12-09", "task_used": 1}
        preview = await send("/后台任务 预览 后台计算：(2+3)^2", 65, other)
        assert "预览 t2" in preview and "不调用模型" in preview
        calc_confirm = preview.split("发送：")[1]
        assert "没有可确认" in await send(calc_confirm, 66)
        assert "已排队" in await send(calc_confirm, 67, other)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        assert "计算结果：25" in await send("/后台任务 结果 t2", 68, other)
        model.assert_not_called()
    finally:
        matcher.destroy()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "state"),
    [("one_failed", "done"), ("all_failed", "failed"), ("revoked", None)],
)
async def test_project_member_failure_uses_qq_summary_without_overriding_revocation(
    platform: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    state: str | None,
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    assert platform is not None
    member_calls: list[str] = []
    using_scope = True

    async def current() -> bool:
        return using_scope

    async def complete(
        messages: list[Any], tools: list[Any], *, tool_choice: str
    ) -> ChatCompletionMessage | None:
        nonlocal using_scope
        assert tool_choice == "auto"
        assert [tool["function"]["name"] for tool in tools] == ["finish"]
        content = messages[1]["content"]
        if "寻找位置" in content:
            member_calls.append("位置")
            if mode == "revoked":
                using_scope = False
            return None
        if "寻找动作" in content:
            member_calls.append("动作")
            return (
                None
                if mode == "all_failed"
                else ChatCompletionMessage(role="assistant", content="猫在睡觉")
            )
        assert "【位置 没做成】" in content and "原文：猫睡在窗口" not in content
        member_calls.append("汇总")
        if mode == "all_failed":
            return None
        assert "猫在睡觉" in content
        return ChatCompletionMessage(role="assistant", content="猫在睡觉，位置未知")

    monkeypatch.setattr(
        private_tasks.private_agent_config, "private_agent_task_daily", 9
    )
    key = TelegramTextHistoryKey(
        12,
        agent_identity.TelegramPrivateAgentIdentity(
            ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, "1000"), -4
        ),
    )
    members = [
        {"name": "位置", "goal": "寻找位置"},
        {"name": "动作", "goal": "寻找动作"},
        {"name": "汇总", "goal": "合并已知结果", "depends_on": ["位置", "动作"]},
    ]
    box = background_tasks.DateTaskInbox(
        tmp_path, key, 11, _project_message(members),
        datetime(2026, 12, 9, tzinfo=timezone.utc), current, complete,
    )
    ident = (await box.propose({"goal": "整理原文"}))["task_id"]
    assert box.preview
    confirmation = box.preview.split("发送：")[1]
    assert "已排队" in await replace(box, source=12, text=confirmation).confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    if mode == "revoked":
        assert member_calls == ["位置"]
        using_scope = True
        result = await box.manage({"action": "result", "id": ident})
        assert result["state"] == "failed" and "details" not in result
        return
    assert member_calls == ["位置", "动作", "汇总"]
    result = await box.manage({"action": "result", "id": ident})
    assert result["state"] == state
    assert "位置：没做成" in result["details"]
    if mode == "one_failed":
        assert result["summary"] == "猫在睡觉，位置未知"
        assert "动作：猫在睡觉" in result["details"]
    else:
        assert "summary" not in result and "汇总：没做成" in result["details"]


@pytest.mark.asyncio
async def test_background_workspace_inventory_is_native_scoped_and_read_only(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks as task,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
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
    cfg = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS_ROOT": str(tmp_path),
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": ",".join(
            f"{b.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}" for b in (bot, other)
        ),
    }
    setting = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS"
    scope = _scope(bot.self_id)
    model = AsyncMock(side_effect=AssertionError("listing must not use model"))

    async def list_files(name: str, args: Any, **options: Any) -> dict[str, Any]:
        assert name == "computer_files"
        assert args == {"action": "list", "prefix": "inbox/"}
        assert options["telegram_scope"] == scope
        assert await options["before_attempt"]()
        return {
            "files": [{"ref": "sandbox:inbox/report.txt", "size": "3 KB"}], "total": 1
        }

    port = AsyncMock(side_effect=list_files)
    monkeypatch.setattr(task, "execute_computer_tool", port)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=cfg, complete=model
    )
    assert matcher is not None
    mid = 101

    async def send(text: str, target: Any = bot) -> str:
        nonlocal mid
        mid += 1
        packet = _update(text)
        packet["message"]["message_id"] = mid
        await target.handle_event(Event.parse_event(packet))
        return sent[-1]["text"]

    try:
        request = "/后台任务 预览 后台查看工作区：inbox/"
        assert "未获准" in await send(request)
        cfg[setting] = "1"
        assert "用法" in await send("/后台任务 预览 后台查看工作区：inbox/../")
        preview = await send(request)
        assert "不读正文" in preview
        port.assert_not_called()
        confirm = preview.split("发送：")[1]
        assert "没有可确认" in await send(confirm, other)
        cfg[setting] = "0"
        assert "没有可确认" in await send(confirm)
        port.assert_not_called()
        cfg[setting] = "1"
        assert "已排队" in await send(confirm)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        ident = confirm.split()[1]
        assert "inbox/report.txt（3 KB）" in await send(f"/后台任务 结果 {ident}")
        port.assert_awaited_once()
        cfg[setting] = "0"
        assert "report.txt" not in await send(f"/后台任务 结果 {ident}")
        model.assert_not_called()
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_native_follow_up_reuses_qq_context_without_files(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    other = _bot(bot.adapter, "34")
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    for flag in ("enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(private_agent_config, f"private_agent_{flag}", True)
    cfg = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS_ROOT": str(tmp_path),
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": ",".join(
            f"{b.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}" for b in (bot, other)
        ),
    }

    def seed(record: dict[str, Any]) -> None:
        for preset, state in [
            ("summarize", "done"),
            ("workspace_inventory", "done"),
            ("summarize", "failed"),
        ]:
            private_tasks.append_record_task(record, {
                "title": "会议安排", "status": state, "preset": preset,
                "summary": "周四开会", "details": "讨论室 A",
                "files": ["sandbox:out/private.txt"],
            })

    scope = _scope(bot.self_id)
    update_telegram_background_tasks(tmp_path, scope, seed)

    async def worker(messages: list[Any], tools: list[Any], **_options: Any) -> Any:
        assert [tool["function"]["name"] for tool in tools] == [
            "finish", "ask_user", "report_progress"
        ]
        prompt = messages[1]["content"]
        assert all(
            part in prompt
            for part in ("改成要点", "接着上次的「会议安排」做", "周四开会", "讨论室 A")
        )
        assert "private.txt" not in prompt
        return ChatCompletionMessage(role="assistant", content="• 周四在讨论室 A 开会")

    complete = AsyncMock(side_effect=worker)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=cfg, complete=complete
    )
    assert matcher is not None
    mid = 200

    async def send(text: str, target: Any = bot) -> str:
        nonlocal mid
        mid += 1
        packet = _update(text)
        packet["message"]["message_id"] = mid
        await target.handle_event(Event.parse_event(packet))
        return sent[-1]["text"]

    try:
        request = "/后台任务 继续 t1 改成要点"
        assert "没有这个任务" in await send(request, other)
        assert "没有这个任务" in await send(request.replace("t1", "t2"))
        assert "不是一件做完的事" in await send(request.replace("t1", "t3"))
        preview = await send(request)
        assert "预览 t4" in preview and "不使用工具或文件" in preview
        assert "周四开会" not in preview
        confirm = preview.split("发送：")[1]
        assert "没有可确认" in await send(confirm, other)
        complete.assert_not_called()
        assert "已排队" in await send(confirm)
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        assert "周四在讨论室 A 开会" in await send("/后台任务 结果 t4")
        complete.assert_awaited_once()
        stored = update_telegram_background_tasks(tmp_path, scope, dict)["tasks"][-1]
        assert stored["follow_up_of"] == "t1" and stored["brief"] == ""
        assert not stored["toolsets"] and "source_text" not in stored
    finally:
        matcher.destroy()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("mode", ["single", "project"])
@pytest.mark.parametrize(
    ("action", "tool", "label"), [
        ("info", "computer_files", "工作区可用状态"),
        ("list", "computer_kits", "可委派的电脑能力目录"),
    ],
)
async def test_worker_workspace_view_requires_approval_at_preview_and_confirm(
    tmp_path: Path, mode: str, action: str, tool: str, label: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    current = AsyncMock(return_value=True)
    allowed = AsyncMock(return_value=False)
    completion = AsyncMock()
    text = (
        _project_message([
            {
                "name": "状态", "goal": "查询是否可用", "tools": ["computer"],
                "computer_action": action,
            },
            {"name": "复核", "goal": "复核状态", "depends_on": ["状态"]},
        ])
        if mode == "project"
        else f'后台用工具[computer] 查询电脑：{{"action":"{action}"}}'
    )
    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("31"), 1, text, datetime.now(timezone.utc),
        current=current, complete=completion, workspace_allowed=allowed,
    )
    args = {"goal": "整理原文"} if mode == "project" else {
        "goal": "查询电脑", "tools": [tool],
    }
    with pytest.raises(ToolError, match="未获准"):
        await inbox.propose(args)
    allowed.return_value = True
    await inbox.propose(args)
    assert inbox.preview and label in inbox.preview
    confirm = replace(inbox, source=2, text=inbox.preview.split("发送：")[1])
    allowed.return_value = False
    assert "没有可确认" in await confirm.confirm()
    completion.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_worker_workspace_status_reuses_computer_scope_and_returns_boolean_only(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        worker_tools as binding,
    )

    scope = _scope("32")
    current = AsyncMock(return_value=True)
    allowed = AsyncMock(return_value=True)
    revoked = False

    async def original(name: str, args: Any, **options: Any) -> dict[str, Any]:
        assert name == "computer_files" and args == {"action": "info"}
        assert options["telegram_scope"] == scope
        assert await options["before_attempt"]()
        if revoked:
            allowed.return_value = False
        return {
            "available": True, "workspace": "private", "quota": {"inbox_bytes": 123},
        }

    dispatch = AsyncMock(side_effect=original)
    monkeypatch.setattr(binding, "execute_computer_tool", dispatch)
    options = {"now": datetime.now(timezone.utc), "current": current}
    assert not binding.bind_scoped_worker_tools(scope, ("computer_files",), **options)
    (tool,) = binding.bind_scoped_worker_tools(
        scope, ("computer_files",), workspace_allowed=allowed, **options
    )
    properties = tool.schema["function"]["parameters"]["properties"]
    assert properties["action"]["enum"] == ["info"]
    assert not (await tool.execute({"action": "list"}))["ok"]
    assert not (await tool.execute({"action": "info", "prefix": "out/"}))["ok"]
    dispatch.assert_not_awaited()
    assert (await tool.execute({"action": "info"})) == {
        "ok": True, "result": {"available": True},
    }
    revoked = True
    assert not (await tool.execute({"action": "info"}))["ok"]
    dispatched_before = dispatch.await_count
    assert not (await tool.execute({"action": "info"}))["ok"]
    assert dispatch.await_count == dispatched_before


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_project_members_share_qq_capacity_and_do_not_wait_for_unrelated_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace as replace_dataclass

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    monkeypatch.setattr(private_agent_config, "private_agent_task_slots", 2)
    monkeypatch.setattr(private_agent_config, "private_agent_task_per_user", 2)
    monkeypatch.setattr(private_agent_config, "private_agent_task_daily", 10)
    monkeypatch.setattr(private_tasks, "_global_sem", None)
    slow_started, release_slow = asyncio.Event(), asyncio.Event()
    fast_started, dependent_done = asyncio.Event(), asyncio.Event()

    async def summarize(
        _self: background_tasks.DateTaskInbox, brief: str, *, title: str, **_kwargs: Any
    ) -> str:
        if title == "慢成员":
            slow_started.set()
            await release_slow.wait()
            return "较慢的结果"
        if title == "快成员":
            fast_started.set()
            await slow_started.wait()
            return "独立结果"
        assert title == "子成员"
        assert "独立结果" in brief and "原文" not in brief
        assert not release_slow.is_set()
        dependent_done.set()
        return "已复核"

    monkeypatch.setattr(background_tasks.DateTaskInbox, "summarize", summarize)
    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("37"), 1, _project_message([
            {"name": "慢成员", "goal": "左支"},
            {"name": "快成员", "goal": "右支"},
            {"name": "子成员", "goal": "复核", "depends_on": ["快成员"]},
        ]), datetime.now(timezone.utc), current=AsyncMock(return_value=True),
        complete=AsyncMock(),
    )
    await inbox.propose({"goal": "整理原文"})
    assert inbox.preview
    confirm = replace_dataclass(inbox, source=2, text=inbox.preview.split("发送：")[1])
    driver = None
    try:
        # A QQ worker already owns one of the two global slots.
        async with private_tasks.worker_slots(77):
            assert "已排队" in await confirm.confirm()
            (driver,) = private_tasks._running.values()
            await asyncio.wait_for(slow_started.wait(), 2)
            await asyncio.sleep(0)
            assert not fast_started.is_set()
        await asyncio.wait_for(dependent_done.wait(), 2)
        assert not driver.done()
        release_slow.set()
        await asyncio.wait_for(driver, 2)
    finally:
        if driver is not None and not driver.done():
            driver.cancel()
            await asyncio.gather(driver, return_exceptions=True)
    result = await inbox.manage({"action": "result", "id": "t1"}, native_result=True)
    assert result["status"] == "已完成" and result["plan"] == "3/3 步"


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_cancel_project_releases_children_and_existing_qq_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    monkeypatch.setattr(private_agent_config, "private_agent_task_slots", 1)
    monkeypatch.setattr(private_agent_config, "private_agent_task_per_user", 1)
    monkeypatch.setattr(private_tasks, "_global_sem", None)
    started, exited, hold = asyncio.Event(), asyncio.Event(), asyncio.Event()
    members_started: list[str] = []

    async def summarize(
        _self: background_tasks.DateTaskInbox,
        _brief: str,
        *,
        title: str,
        **_kwargs: Any,
    ) -> str:
        members_started.append(title)
        started.set()
        try:
            await hold.wait()
        finally:
            exited.set()
        return "不应交付"

    monkeypatch.setattr(background_tasks.DateTaskInbox, "summarize", summarize)
    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("38"), 1, "", datetime.now(timezone.utc),
        current=AsyncMock(return_value=True), complete=AsyncMock(),
    )
    spec = json.dumps([
        {"name": "工作中", "goal": "第一项"},
        {"name": "排队中", "goal": "第二项"},
    ])
    driver = asyncio.create_task(inbox.run_project("原文", spec, progress=MagicMock()))
    try:
        await asyncio.wait_for(started.wait(), 2)
    finally:
        driver.cancel()
        await asyncio.gather(driver, return_exceptions=True)
    assert driver.cancelled() and exited.is_set()
    assert members_started == ["工作中"]

    async def qq_can_start() -> None:
        async with private_tasks.worker_slots(77):
            return

    await asyncio.wait_for(qq_can_start(), 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["notify", "default", "revoked"])
async def test_explicit_completion_notification_follows_native_confirmation(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    for flag in ("enabled", "auto_reply", "tasks_enabled"):
        monkeypatch.setattr(private_agent_config, f"private_agent_{flag}", True)
    cfg = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS_ROOT": str(tmp_path),
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        ),
    }
    release = asyncio.Event()
    original = background_tasks.DateTaskInbox._run_preset

    async def pause_result(
        self: background_tasks.DateTaskInbox, *args: Any, **kwargs: Any
    ) -> Any:
        if mode == "revoked":
            await release.wait()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(background_tasks.DateTaskInbox, "_run_preset", pause_result)
    model = AsyncMock(side_effect=AssertionError("native calculation uses no model"))
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=cfg, complete=model
    )
    assert matcher is not None

    async def dispatch(text: str, mid: int) -> None:
        packet = _update(text)
        packet["message"]["message_id"] = mid
        await bot.handle_event(Event.parse_event(packet))

    try:
        await dispatch(f"/后台任务 预览 {_DATES}", 80)
        preview = sent[-1]["text"]
        assert "在确认命令末尾加「通知」" in preview
        confirm = preview.split("发送：")[1]
        before = len(sent)
        await dispatch(confirm if mode == "default" else f"{confirm} 通知", 81)
        assert "已排队" in sent[before]["text"]
        if mode == "revoked":
            cfg["YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND"] = "0"
        release.set()
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        notices = [
            line["text"] for line in sent if line["text"].startswith("后台任务 t1")
        ]
        expected = ["后台任务 t1 已完成。用 /后台任务 结果 t1 查看。"]
        assert notices == (expected if mode == "notify" else [])
        await dispatch("/后台任务 结果 t1", 82)
        assert "相差 2 天" in sent[-1]["text"]
        model.assert_not_called()
    finally:
        release.set()
        matcher.destroy()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_provider_transport_failure_persists_terminal_state_and_notifies(
    tmp_path: Path
) -> None:
    from dataclasses import replace as replace_dataclass

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    report = AsyncMock()
    complete = AsyncMock(side_effect=OSError("provider response with internal context"))
    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("39"), 1, "后台总结：周四交报告",
        datetime.now(timezone.utc), current=AsyncMock(return_value=True),
        complete=complete, report_state=report,
    )
    await inbox.propose({"goal": "总结原文"})
    assert inbox.preview
    command = inbox.preview.split("发送：")[1]
    assert "已排队" in await replace_dataclass(
        inbox, source=2, text=f"{command} 通知"
    ).confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    done = await inbox.manage({"action": "result", "id": "t1"}, native_result=True)
    assert done["state"] == "failed"
    report.assert_awaited_once_with(
        "后台任务 t1 未完成。用 /后台任务 结果 t1 查看。"
    )
    complete.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("mode", ["answer", "cancel", "lost_context", "expired"])
async def test_native_worker_clarification_reuses_qq_context_without_widening_scope(  # noqa: PLR0915
    tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    question = "给哪位读者看？"
    answer = "写给学生"
    requests: list[list[str]] = []

    async def complete(messages: list[Any], tools: list[Any], **_kw: Any) -> Any:
        names = [tool["function"]["name"] for tool in tools]
        assert names.pop() == "report_progress"
        requests.append(names)
        assert "周四交报告" in messages[1]["content"]
        if names == ["finish", "ask_user"]:
            return ChatCompletionMessage.model_validate({
                "role": "assistant",
                "tool_calls": [{
                    "id": "ask", "type": "function", "function": {
                        "name": "ask_user",
                        "arguments": json.dumps({"question": question}),
                    },
                }],
            })
        assert names == ["finish"]
        assert json.loads(messages[-2]["content"])["ok"]
        assert messages[-1]["role"] == "user" and answer in messages[-1]["content"]
        return ChatCompletionMessage(role="assistant", content="同学们，周四交报告")

    report = AsyncMock()
    owner = AsyncMock(return_value=True)
    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("39"), 1, "后台总结：周四交报告",
        datetime.now(timezone.utc), current=owner, complete=complete,
        report_state=report,
    )

    async def command(text: str, *, source: int = 3, **kwargs: Any) -> str:
        bound = replace(inbox, text=f"/后台任务 {text}", source=source, **kwargs)
        return await bound.command()

    await inbox.propose({"goal": "总结原文"})
    assert inbox.preview and "最多等你补充一次" in inbox.preview
    response = f"回答 t1 {answer}"
    assert "没有正在等待" in await command(response)  # Not a preview confirmation.
    confirm = inbox.preview.split("发送：")[1]
    assert "已排队" in await replace(
        inbox, source=2, text=f"{confirm} 通知"
    ).confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)

    view = await inbox.manage({"action": "result", "id": "t1"})
    assert view["state"] == "blocked" and view["status"] == "等你回答"
    assert "question" not in view
    assert question in await command("结果 t1")
    assert question not in await command("列表")
    record = update_telegram_background_tasks(
        tmp_path, inbox.key, lambda record: record
    )
    persisted = json.dumps(record, ensure_ascii=False)
    assert "周四交报告" not in persisted and "tool_calls" not in persisted
    report.assert_awaited_once_with("后台任务 t1 需要补充。用 /后台任务 结果 t1 查看。")

    assert "没有正在等待" in await command(response, source=2)
    assert "没有正在等待" in await command(response, key=_scope("40"))
    assert "没有正在等待" in await command(response, key=_scope("39", TELEGRAM_ID + 1))
    assert "没有正在等待" in await command(
        response, key=_scope("39", canonical=_STORAGE_ID + 1)
    )
    assert "没有正在等待" in await command(
        response, current=AsyncMock(return_value=False)
    )
    assert "没有可确认" in await replace(inbox, source=4, text=confirm).confirm()

    if mode == "cancel":
        assert "已取消" in await command("取消 t1", source=4)
    elif mode in {"lost_context", "expired"}:
        key = inbox.runner_key("t1")
        if mode == "expired":
            monkeypatch.setattr(private_tasks, "CONTEXT_TTL", timedelta(0))
        else:
            # A restart cannot auto-replay a private conversation from disk.
            private_tasks.stop_runner(key)
        assert "没做成" in await command("结果 t1", source=4)
    else:
        replies = await asyncio.gather(
            command(response, source=4), command(response, source=5)
        )
        assert sum("已重新排队" in reply for reply in replies) == 1
        assert sum("没有正在等待" in reply for reply in replies) == 1
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
        assert "同学们，周四交报告" in await command("结果 t1", source=5)
        report.assert_awaited_with("后台任务 t1 已完成。用 /后台任务 结果 t1 查看。")
    assert "没有正在等待" in await command(response, source=6)
    assert not private_tasks.has_worker_context(inbox.runner_key("t1"))
    expected = [["finish", "ask_user"], ["finish"]] if mode == "answer" else [
        ["finish", "ask_user"],
    ]
    assert requests == expected


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_native_task_progress_reuses_qq_without_pushing_or_storing_model_text(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    release = asyncio.Event()
    running = asyncio.Event()
    raw = "未经验证的模型原文"
    notices = AsyncMock()

    async def complete(messages: list[Any], tools: list[Any], **_kw: Any) -> Any:
        assert tools[-1]["function"]["name"] == "report_progress"
        if messages[-1]["role"] == "tool":
            running.set()
            await release.wait()
            return ChatCompletionMessage(role="assistant", content="摘要写完")
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": cid, "type": "function", "function": {
                    "name": "report_progress",
                    "arguments": json.dumps({"note": raw, **args}),
                }}
                for cid, args in (
                    ("one", {"step": 1, "total": 2}),
                    ("repeat", {"step": 1, "total": 3}),
                    ("invalid", {"step": 3, "total": 2}),
                    ("no-step", {}),
                )
            ],
        })

    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("39"), 1, "后台总结：周四交报告",
        datetime.now(timezone.utc), current=AsyncMock(return_value=True),
        complete=complete, report_state=notices,
    )
    await inbox.propose({"goal": "总结原文"})
    assert inbox.preview
    confirmed = replace(inbox, source=2, text=inbox.preview.split("发送：")[1])
    assert "已排队" in await confirmed.confirm()
    try:
        await asyncio.wait_for(running.wait(), 2)
        query = replace(inbox, text="/后台任务 结果 t1", source=3)
        native = await query.command()
        assert "进行中" in native and "已完成 1/2 步" in native and raw not in native
        shown = await query.manage({"action": "result", "id": "t1"})
        assert "progress" not in shown
        assert "没有这个任务" in await replace(query, key=_scope("40")).command()
        info = update_telegram_background_tasks(
            tmp_path, inbox.key, lambda row: row["tasks"][0]["progress"]
        )
        assert len(info) == 1 and raw not in json.dumps(info, ensure_ascii=False)
        notices.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    notices.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("approved", ["toolbox", "schedules"])
async def test_worker_answer_keeps_the_original_scoped_tools(
    tmp_path: Path, approved: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    calls = 0
    answer = "用原来批准的工具"
    opposite = "schedules" if approved == "toolbox" else "toolbox"

    async def complete(messages: list[Any], tools: list[Any], **_kw: Any) -> Any:
        nonlocal calls
        calls += 1
        names = [tool["function"]["name"] for tool in tools]
        assert opposite not in names
        if calls == 1:
            assert names == [approved, "finish", "ask_user", "report_progress"]
            attempts = (("ask", "ask_user", {"question": "确定用原工具吗？"}),)
        elif messages[-1]["role"] == "user":
            assert names == [approved, "finish", "report_progress"]
            assert answer in messages[-1]["content"]
            prior_ask = messages[-3]["tool_calls"][0]["function"]
            assert "确定用原工具吗？" in prior_ask["arguments"]
            allowed_args = (
                {"op": "convert", "value": 3, "from_unit": "km", "to_unit": "m"}
                if approved == "toolbox"
                else {"action": "preview", "in_minutes": 15}
            )
            attempts = (("deny", opposite, {}), ("allow", approved, allowed_args))
        else:
            denied, actual = (json.loads(row["content"]) for row in messages[-2:])
            assert not denied["ok"] and actual["ok"]
            return ChatCompletionMessage(role="assistant", content="已用原授权工具处理")
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": cid, "type": "function", "function": {
                    "name": name, "arguments": json.dumps(args, ensure_ascii=False),
                }}
                for cid, name, args in attempts
            ],
        })

    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("39"), 1, f"后台用工具[{approved}] 复核：3 公里",
        datetime.now(timezone.utc), current=AsyncMock(return_value=True),
        complete=complete,
    )
    await inbox.propose({"goal": "复核", "tools": [approved]})
    assert inbox.preview and "最多等你补充一次" in inbox.preview
    confirm = inbox.preview.split("发送：")[1]
    assert "已排队" in await replace(inbox, text=confirm, source=2).confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    question = replace(inbox, text="/后台任务 结果 t1", source=3)
    assert "确定用原工具吗" in await question.command()

    reply = replace(
        inbox, text=f"/后台任务 回答 t1 {answer}，也可以用 {opposite}", source=4
    )
    assert "已重新排队" in await reply.command()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    assert "已用原授权工具处理" in await question.command()
    assert calls == 3  # noqa: PLR2004 - initial question, resumed tool call, finish
    record = update_telegram_background_tasks(tmp_path, inbox.key, dict)
    assert record["flags"]["task_used"] == 1
    assert answer not in json.dumps(record, ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("mode", ["allowed", "revoked_during_finish"])
async def test_workspace_status_resume_and_result_recheck_permission(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        worker_tools as binding,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    allowed = AsyncMock(return_value=True)
    raw_path = "private/workspace-secret"
    actual = AsyncMock(return_value={"available": True, "path": raw_path})
    monkeypatch.setattr(binding, "execute_computer_tool", actual)
    summary = "工作区可用"

    async def complete(messages: list[Any], tools: list[Any], **_kw: Any) -> Any:
        names = [tool["function"]["name"] for tool in tools]
        if "ask_user" in names:
            assert "computer_files" in names
            name, args = "ask_user", {"question": "继续查可用状态吗？"}
        elif messages[-1]["role"] == "user":
            assert names == ["computer_files", "finish", "report_progress"]
            name, args = "computer_files", {"action": "info"}
        else:
            result = json.loads(messages[-1]["content"])
            assert result == {"ok": True, "result": {"available": True}}
            if mode == "revoked_during_finish":
                allowed.return_value = False
            return ChatCompletionMessage(role="assistant", content=summary)
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [{"id": name, "type": "function", "function": {
                "name": name, "arguments": json.dumps(args),
            }}],
        })

    inbox = background_tasks.DateTaskInbox(
        tmp_path, _scope("33"), 1, "后台用工具[computer_files] 核对：只查状态",
        datetime.now(timezone.utc), current=AsyncMock(return_value=True),
        complete=complete, workspace_allowed=allowed,
    )
    await inbox.propose({"goal": "核对", "tools": ["computer_files"]})
    assert inbox.preview and "最多等你补充一次" in inbox.preview
    confirm = inbox.preview.split("发送：")[1]
    assert "已排队" in await replace(inbox, text=confirm, source=2).confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    query = replace(inbox, text="/后台任务 结果 t1", source=3)
    reply = replace(inbox, text="/后台任务 回答 t1 查状态", source=5)
    assert "继续查可用状态吗" in await query.command()
    allowed.return_value = False
    assert "获准" in await query.command()
    assert "没有正在等待" in await reply.command()
    actual.assert_not_called()
    allowed.return_value = True
    assert "已重新排队" in await reply.command()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    actual.assert_awaited_once()
    allowed.return_value = True
    result = await query.command()
    assert ("已完成" in result and summary in result) == (mode == "allowed")
    assert raw_path not in result
    if mode == "allowed":
        assert query.workspace_result
        with pytest.raises(ToolError, match="获准"):
            await inbox.manage({"action": "result", "id": "t1"})
        follow_up = replace(inbox, text="/后台任务 继续 t1 概述结果", source=7)
        assert "不能作为新任务" in await follow_up.command()
    allowed.return_value = False
    assert summary not in await query.command()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("mode", ["normal", "revoked_after_search", "no_search"])
@pytest.mark.parametrize("kind", ["single", "project"])
async def test_scoped_background_web_search_uses_qq_service(  # noqa: C901, PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, kind: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
        task_policy,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.web_scope import (
        telegram_private_web_scope,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError
    from src.plugins.yawn_core.yawn_agent.web_search import client, policy

    query = "Python 3.10 发布说明"
    summary = "离线：Python 3.10 发布说明"
    owner = _scope("39")
    allowed = AsyncMock(return_value=True)
    current = AsyncMock(return_value=True)
    workspace_allowed = AsyncMock(return_value=True)
    monkeypatch.setattr(policy, "STATE_DIR", tmp_path / "web")
    monkeypatch.setattr(client, "find_api_key", lambda: "test-only")
    hit = client.SearchHit(
        title="发布说明", url="https://example.com/releases", summary="离线摘要",
    )

    async def search(keywords: str, **_kw: Any) -> Any:
        assert keywords == query
        if mode == "revoked_after_search":
            allowed.return_value = False
        return client.SearchResponse(keywords, (hit,), 1, 0)

    provider = AsyncMock(side_effect=search)
    monkeypatch.setattr(
        client, "DeepSeekWebClient", lambda: MagicMock(search=provider),
    )

    async def complete(messages: list[Any], tools: list[Any], **_kw: Any) -> Any:
        names = [entry["function"]["name"] for entry in tools]
        if kind == "project" and "web_search" not in names:
            assert names == ["finish"]
            assert "猫睡在窗口" not in str(messages)
            if mode != "normal":
                assert summary not in str(messages)
                return None
            assert summary in str(messages)
            return ChatCompletionMessage(role="assistant", content=summary)
        if kind == "project":
            assert "猫睡在窗口" in str(messages)
        assert names == (
            ["web_search", "finish"] if kind == "project"
            else ["web_search", "finish", "report_progress"]
        )
        params = tools[0]["function"]["parameters"]["properties"]
        assert params["query"]["enum"] == [query]
        if mode == "no_search":
            return ChatCompletionMessage(role="assistant", content="假称已经核实")
        if messages[-1]["role"] == "tool":
            blocked, invalid, success = (
                json.loads(row["content"]) for row in messages[-3:]
            )
            assert not blocked["ok"] and not invalid["ok"] and success["ok"]
            assert "离线摘要" in str(success)
            return ChatCompletionMessage(role="assistant", content=summary)
        attempts = (
            ("fetch", "web_fetch", {"target": "https://example.com/releases"}),
            ("wrong", "web_search", {"query": "模型改写"}),
            ("exact", "web_search", {"query": query}),
        )
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": cid, "type": "function", "function": {
                    "name": name, "arguments": json.dumps(args, ensure_ascii=False),
                }}
                for cid, name, args in attempts
            ],
        })

    scope = telegram_private_web_scope(owner, 1, allowed)
    assert scope is not None
    prefix = "后台用工具[web] 查公开资料："
    source = json.dumps({"query": query}, ensure_ascii=False)
    request = prefix + source if mode == "normal" else (
        f"后台用工具[web_search] 查公开资料：{query}"
    )
    approved: dict[str, Any] = {"goal": "查公开资料", "tools": ["web_search"]}
    if kind == "project":
        leaf = {"name": "查资料", "goal": "找发布说明", "tools": ["web_search"]}
        root = {**leaf, "query": query, "tools": ["web"]}
        dependent = {"name": "整理", "goal": "整理结果", "depends_on": ["查资料"]}
        for bad in (leaf, {**root, "tools": ["toolbox"]}, {**root, "query": " "},
                    {**root, "tools": ["web_search", "computer_files"]},
                    {**root, "tools": ["web_search", "web_fetch", "toolbox"]}):
            with pytest.raises(ToolError):
                task_policy.project_definition(json.dumps([bad, dependent]))
        request = _project_message([root, dependent])
        approved = {"goal": "整理原文"}
    inbox = background_tasks.DateTaskInbox(
        tmp_path, owner, 1, request,
        datetime.now(timezone.utc), current=current, complete=complete,
        web_scope=scope, workspace_allowed=workspace_allowed,
    )
    for bad in (
        '{"query":"A","query":"B"}',
        '{"query":"A","target":"https://example.com"}',
        '{"target":"http://127.0.0.1"}',
        '[["query","A"]]',
    ):
        assert replace(inbox, text=prefix + bad).goal is None
    with pytest.raises(ToolError, match="未获准联网"):
        await replace(inbox, web_scope=None).propose(approved)
    await inbox.propose(approved)
    assert inbox.preview and f"搜索一次「{query}」" in inbox.preview
    if kind == "project":
        assert "整理（依赖：查资料）" in inbox.preview
    assert provider.await_count == 0
    confirmation = replace(inbox, text=inbox.preview.split("发送：")[1], source=2)
    allowed.return_value = False
    assert "没有可确认" in await confirmation.confirm()
    allowed.return_value = True
    assert "已排队" in await confirmation.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    if mode != "no_search":
        provider.assert_awaited_once()
        ledger = json.loads(scope.ledger.read_text(encoding="utf-8"))
        assert ledger["flags"]["web_used"] == 1
    else:
        provider.assert_not_awaited()
    record = update_telegram_background_tasks(inbox.root, owner, dict)
    result = record["tasks"][-1]
    assert result["status"] == ("done" if mode == "normal" else "failed")
    if kind == "project" and mode == "no_search":
        assert "假称已经核实" not in str(result)
    else:
        assert result.get("summary") == (summary if mode == "normal" else None)
    assert summary not in str(await inbox.manage({"action": "list"}))
    with pytest.raises(ToolError, match="本人私聊"):
        await inbox.manage({"action": "result", "id": "t1"})
    if mode == "normal":
        native = replace(inbox, text="/后台任务 结果 t1", source=3)
        assert summary in await native.command()
        assert native.web_result
        if kind == "project":
            assert "查资料：" in await native.command()
        continued = replace(inbox, text="/后台任务 继续 t1 做总结", source=4)
        assert "不能作为新任务的输入" in await continued.command()
        assert await native.result_is_current()
        if kind == "project":
            # Combined scoped result sends must honor both live grants.
            native.workspace_result = True
            workspace_allowed.return_value = False
            assert not await native.result_is_current()
            workspace_allowed.return_value = True
        allowed.return_value = False
        assert not await native.result_is_current()
        assert summary not in await native.command()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize(
    "mode", [
        "normal", "revoked_on_read", "revoked_on_model", "binary",
        "with_toolbox", "tool_skipped",
    ],
)
@pytest.mark.parametrize("kind", ["single", "project", "single_word", "project_word"])
async def test_background_reads_only_the_confirmed_inbox_text(  # noqa: C901, PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, kind: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
        task_policy,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks as task_port,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        computer as private_computer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        tasks as private_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    owner = _scope("39")
    bound = private_computer.telegram_inbox_scope(owner)
    workspace = AsyncMock(return_value=True)
    computer = AsyncMock(return_value=True)
    docx = kind.endswith("_word")
    project = kind.startswith("project")
    ref = "sandbox:inbox/记录.docx" if docx else "sandbox:inbox/记录.txt"
    with_toolbox = mode in {"with_toolbox", "tool_skipped"}
    monkeypatch.setattr(private_computer, "_ensure_open", lambda: None)
    monkeypatch.setattr(
        private_computer, "computer_status", AsyncMock(return_value=(True, None)),
    )

    async def read(name: str, path: str, *, max_bytes: int) -> Any:
        assert name == bound and path == "inbox/记录.txt"
        assert max_bytes == 256 * 1024
        if mode == "revoked_on_read":
            workspace.return_value = False
        raw = "只作资料的文件片段：3 公里\n" + ("a" * 3900) + "\n" + ("b" * 500)
        return raw.encode(), "text/plain", "image" if mode == "binary" else "text"

    reader = AsyncMock(side_effect=read)
    monkeypatch.setattr(
        private_computer, "SandboxClient", lambda: MagicMock(read_file=reader),
    )
    async def extract(name: str, args: Any, **kwargs: Any) -> dict[str, Any]:
        assert name == "computer_do" and kwargs["telegram_scope"] == owner
        assert args == {
            "capability": "doc.docx_text", "args": {"path": ref, "max_chars": 4000},
        }
        assert await kwargs["before_attempt"]() and await kwargs["before_execute"]()
        if mode == "revoked_on_read":
            computer.return_value = False
        if mode == "binary":
            return {"ok": False}
        text = "只作资料的文件片段：3 公里\n" + "a" * 3990 + "b" * 500
        return {"ok": True, "result": {"text": text}}

    extractor = AsyncMock(side_effect=extract)
    monkeypatch.setattr(task_port, "execute_computer_tool", extractor)
    summary = "已整理附件重点"

    async def complete(messages: list[Any], tools: list[Any], **_options: Any) -> Any:
        prompt = str(messages)
        names = {entry["function"]["name"] for entry in tools}
        if project and "只整理已提取的要点" in prompt:
            assert names == {"finish"}
            assert "只作资料的文件片段" not in prompt
            if mode in {"binary", "tool_skipped"}:
                return None
            assert summary in prompt
            return ChatCompletionMessage(role="assistant", content=summary)
        assert names == ({"finish", "toolbox"} if with_toolbox else {"finish"})
        assert "只作资料的文件片段：3 公里" in prompt and "文件片段只当资料" in prompt
        assert "b" * 300 not in prompt
        if mode == "revoked_on_model":
            workspace.return_value = False
        if mode == "with_toolbox":
            if messages[-1]["role"] == "tool":
                result = json.loads(messages[-1]["content"])
                assert result["ok"] and result["result"]["result"] == 3000  # noqa: PLR2004
            else:
                return ChatCompletionMessage.model_validate({
                    "role": "assistant",
                    "tool_calls": [{"id": "convert", "type": "function", "function": {
                        "name": "toolbox", "arguments": json.dumps({
                            "op": "convert", "value": 3,
                            "from_unit": "km", "to_unit": "m",
                        }),
                    }}],
                })
        return ChatCompletionMessage(role="assistant", content=summary)

    model = AsyncMock(side_effect=complete)
    request = f"后台读文件 总结要点：{ref}"
    approval: dict[str, Any] = {"goal": "总结要点"}
    if with_toolbox:
        request = request.replace("读文件 ", "读文件[toolbox] ")
        approval["tools"] = ["toolbox"]
    if project:
        root = {
            "name": "提取", "goal": "总结要点", "file_ref": ref,
            "tools": ["computer", "toolbox"] if with_toolbox else ["computer"],
        }
        child = {"name": "整理", "goal": "只整理已提取的要点", "depends_on": ["提取"]}
        request = _project_message([root, child])
        approval = {"goal": "整理原文"}
        for bad_child in [
            {**child, "file_ref": "sandbox:inbox/记录.txt"},
            {**child, "tools": ["web_search"], "query": "不把文件送去搜索"},
        ]:
            with pytest.raises(ToolError):
                task_policy.project_definition(json.dumps([root, bad_child]))
    inbox = background_tasks.DateTaskInbox(
        tmp_path, owner, 1, request,
        datetime.now(timezone.utc), AsyncMock(return_value=True),
        complete=model, workspace_allowed=workspace, computer_allowed=computer,
    )
    for invalid_ref in (
        "sandbox:inbox/../main.txt", "sandbox:/inbox/记录.txt",
        "sandbox:out/input.txt", "sandbox:inbox/image.png",
    ):
        assert not replace(inbox, text=f"后台读文件 总结要点：{invalid_ref}").goal
    assert not replace(
        inbox, text="后台读文件[web_search] 总结要点：sandbox:inbox/记录.txt",
    ).goal
    error = "未获准运行电脑" if docx else "未获准查看工作区"
    with pytest.raises(ToolError, match=error):
        await replace(inbox, workspace_allowed=None).propose(approval)
    if docx:
        with pytest.raises(ToolError, match="未获准运行电脑"):
            await replace(inbox, computer_allowed=None).propose(approval)
    await inbox.propose(approval)
    assert inbox.preview and ref in inbox.preview
    assert ("小工具箱" in inbox.preview) == with_toolbox
    reader.assert_not_awaited()
    confirmation = replace(inbox, text=inbox.preview.split("发送：")[1], source=2)
    assert "没有可确认" in await replace(confirmation, key=_scope("40")).confirm()
    workspace.return_value = False
    assert "没有可确认" in await confirmation.confirm()
    workspace.return_value = True
    if docx:
        computer.return_value = False
        assert "没有可确认" in await confirmation.confirm()
        computer.return_value = True
    assert "已排队" in await confirmation.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    assert reader.await_count == int(not docx)
    assert extractor.await_count == int(docx)
    computer.return_value = True
    expected_calls = 2 if mode == "with_toolbox" else int(
        mode in {"normal", "revoked_on_model", "tool_skipped"}
    )
    if project and mode in {
        "normal", "binary", "with_toolbox", "tool_skipped",
    }:
        expected_calls += 1
    assert model.await_count == expected_calls
    assert summary not in str(await inbox.manage({"action": "list"}))
    with pytest.raises(ToolError, match="本人私聊"):
        await inbox.manage({"action": "result", "id": "t1"})
    native = replace(inbox, text="/后台任务 结果 t1", source=3)
    if mode in {"normal", "with_toolbox"}:
        delivered = await native.command()
        assert summary in delivered and "仅依据文件前 4000 字" in delivered
        assert await native.result_is_current()
        if docx:
            computer.return_value = False
            assert not await native.result_is_current()
            assert "未获准查询电脑任务结果" in await native.command()
            computer.return_value = True
        workspace.return_value = False
        assert not await native.result_is_current()
    assert summary not in await native.command()
    follow = replace(inbox, text="/后台任务 继续 t1 润色", source=4)
    assert "不能作为新任务" in await follow.command()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["read", "skip", "preview_skipped", "revoked"])
async def test_immediate_worker_reuses_private_agenda_read(
    tmp_path: Path, mode: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    owner, other = _scope("39"), _scope("40")
    assert provision_telegram_private_agenda(tmp_path, owner, (
        TelegramAgendaItem(1, "task", "跑步", None, done=False),
        TelegramAgendaItem(2, "task", "已完成秘密", None, done=True),
    ))
    assert provision_telegram_private_agenda(tmp_path, other, (
        TelegramAgendaItem(1, "task", "邻居秘密", None, done=False),
    ))
    summary = "先安排一次跑步"
    allowed = AsyncMock(return_value=True)

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        assert [tool["function"]["name"] for tool in tools] == [
            "schedules", "toolbox", "todos", "finish", "report_progress",
        ]
        if mode == "skip":
            return ChatCompletionMessage(role="assistant", content="编造结果")
        if messages[-1]["role"] == "tool":
            denied, listing, preview = [
                json.loads(row["content"]) for row in messages[-3:]
            ]
            assert not denied["ok"]
            assert preview["ok"] is (mode != "preview_skipped")
            assert listing["result"]["todos"] == [{"content": "跑步"}]
            assert "秘密" not in str(messages)
            if mode == "revoked":
                allowed.return_value = False
            return ChatCompletionMessage(role="assistant", content=summary)
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": cid, "type": "function", "function": {
                    "name": name, "arguments": json.dumps(args),
                }}
                for cid, name, args in [
                    ("delete", "todos", {"action": "delete"}),
                    ("list", "todos", {"action": "list"}),
                    ("preview", "schedules", {
                        "action": "add" if mode == "preview_skipped" else "preview",
                        "in_minutes": 15,
                    }),
                ]
            ],
        })

    model = AsyncMock(side_effect=complete)
    text = "后台用工具[toolbox,todos,schedules] 排序：按紧急程度列出"
    approval = {"goal": "排序", "tools": ["schedules", "toolbox", "todos"]}
    inbox = background_tasks.DateTaskInbox(
        tmp_path, owner, 1, text, datetime.now(timezone.utc), allowed,
        complete=model, agenda_root=tmp_path,
    )
    with pytest.raises(ToolError, match="没有开启待办"):
        await replace(inbox, agenda_root=None).propose(approval)
    assert not replace(inbox, text=text.replace("toolbox", "web_search")).goal
    await inbox.propose(approval)
    assert inbox.preview and "最多十条未完成待办" in inbox.preview
    assert "定时时间预览" in inbox.preview
    model.assert_not_awaited()
    confirmation = replace(inbox, source=2, text=inbox.preview.split("发送：")[1])
    assert "没有可确认" in await replace(confirmation, key=other).confirm()
    assert "已排队" in await confirmation.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    allowed.return_value = True

    assert summary not in str(await inbox.manage({"action": "list"}))
    with pytest.raises(ToolError, match="只可由本人"):
        await inbox.manage({"action": "result", "id": "t1"})
    native = replace(inbox, text="/后台任务 结果 t1", source=3)
    result = await native.command()
    assert (summary in result) is (mode == "read")
    assert "编造结果" not in result
    assert summary not in await replace(native, agenda_root=None).command()
    follow = replace(inbox, text="/后台任务 继续 t1 润色", source=4)
    assert "不能作为新任务" in await follow.command()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["complete", "revoked", "preview_skipped"])
async def test_project_worker_reuses_private_agenda_read(  # noqa: PLR0915 - full project contract
    tmp_path: Path, *, mode: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
        task_policy,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    revoked = mode == "revoked"
    success = mode == "complete"
    owner = _scope("39")
    allowed = AsyncMock(return_value=True)
    assert provision_telegram_private_agenda(tmp_path, owner, (
        TelegramAgendaItem(1, "task", "待办的原始标题", None, done=False),
    ))
    summary = "项目输出：建议先运动"
    members = [
        {"name": "提取", "goal": "读取本人待办", "tools": ["todos", "schedules"]},
        {"name": "整理", "goal": "整理成员结果", "depends_on": ["提取"]},
    ]
    with pytest.raises(ToolError, match="不能同时联网"):
        task_policy.project_definition(json.dumps([
            members[0], {**members[1], "tools": ["web_search"], "query": "公开资料"},
        ]))
    with pytest.raises(ToolError, match="只可额外使用小工具箱或时间预览"):
        task_policy.project_definition(json.dumps([
            {**members[0], "tools": ["todos", "computer_files"]}, members[1],
        ]))

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        names = [tool["function"]["name"] for tool in tools]
        if "整理成员结果" in str(messages):
            assert names == ["finish"] and not revoked
            assert ("成员成果：运动" in str(messages)) is success
            assert "待办的原始标题" not in str(messages)
            if not success:
                assert "提取 没做成" in str(messages)
            return ChatCompletionMessage(
                role="assistant", content=summary if success else "缺少经核验的时间。",
            )
        assert names == ["schedules", "todos", "finish"]
        if messages[-1]["role"] == "tool":
            assert "待办的原始标题" in messages[-2]["content"]
            if revoked:
                allowed.return_value = False
            return ChatCompletionMessage(role="assistant", content="成员成果：运动")
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": "read", "type": "function", "function": {
                    "name": "todos", "arguments": '{"action":"list"}',
                }},
                {"id": "preview", "type": "function", "function": {
                    "name": "schedules", "arguments": json.dumps({
                        "action": "add" if mode == "preview_skipped" else "preview",
                        "in_minutes": 15,
                    }),
                }},
            ],
        })

    model = AsyncMock(side_effect=complete)
    inbox = background_tasks.DateTaskInbox(
        tmp_path, owner, 1, _project_message(members),
        datetime.now(timezone.utc), allowed, complete=model, agenda_root=tmp_path,
    )
    approval = {"goal": "整理原文"}
    with pytest.raises(ToolError, match="没有开启待办"):
        await replace(inbox, agenda_root=None).propose(approval)
    await inbox.propose(approval)
    assert inbox.preview and "只读本人待办" in inbox.preview
    model.assert_not_awaited()
    confirmation = replace(inbox, source=2, text=inbox.preview.split("发送：")[1])
    assert "没有可确认" in await replace(confirmation, agenda_root=None).confirm()
    assert "已排队" in await confirmation.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    assert model.await_count == (2 if revoked else 3)
    allowed.return_value = True

    assert summary not in str(await inbox.manage({"action": "list"}))
    with pytest.raises(ToolError, match="只可由本人"):
        await inbox.manage({"action": "result", "id": "t1"})
    native = replace(inbox, text="/后台任务 结果 t1", source=3)
    delivered = await native.command()
    assert (summary in delivered) is success
    assert "待办的原始标题" not in delivered
    assert summary not in await replace(native, agenda_root=None).command()
    follow = replace(inbox, text="/后台任务 继续 t1 润色", source=4)
    assert "不能作为新任务" in await follow.command()


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime")
@pytest.mark.parametrize("mode", ["normal", "revoked", "skipped"])
@pytest.mark.parametrize("kind", ["single", "project"])
async def test_background_reads_only_the_exact_approved_public_url(  # noqa: C901, PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, kind: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
        task_policy,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.web_scope import (
        telegram_private_web_scope,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError
    from src.plugins.yawn_core.yawn_agent.web_search import client, policy

    owner = _scope("39")
    allowed = AsyncMock(return_value=True)
    monkeypatch.setattr(policy, "STATE_DIR", tmp_path / "web")
    scope = telegram_private_web_scope(owner, 1, allowed)
    assert scope is not None
    url = "https://example.com/notes"
    summary = "这页解释了用法"
    fetch_enabled = False
    monkeypatch.setattr(
        policy, "load_settings", lambda: policy.WebSearchSettings(
            fetch_enabled=fetch_enabled,
        ),
    )
    monkeypatch.setattr(client, "find_api_key", lambda: "offline")

    async def fetch(value: str) -> Any:
        nonlocal fetch_enabled
        assert value == url
        if mode == "revoked":
            fetch_enabled = False
        return client.FetchedPage(url, "正文标题", "离线页面正文", 0)

    provider = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(client, "DeepSeekWebClient", lambda: MagicMock(fetch=provider))

    async def complete(messages: Any, tools: Any, **_kw: Any) -> Any:
        names = [t["function"]["name"] for t in tools]
        if kind == "project" and "汇总网页结果" in str(messages):
            assert names == ["finish"]
            assert "离线页面正文" not in str(messages)
            if mode == "normal":
                assert summary in str(messages)
                return ChatCompletionMessage(role="assistant", content=summary)
            assert not (mode == "revoked" or "假装已读" in str(messages))
            return None
        assert names == (
            ["web_fetch", "finish", "report_progress"] if kind == "single"
            else ["web_fetch", "finish"]
        )
        props = tools[0]["function"]["parameters"]["properties"]
        assert set(props) == {"target"} and props["target"]["enum"] == [url]
        if mode == "skipped":
            return ChatCompletionMessage(role="assistant", content="假装已读")
        if messages[-1]["role"] == "tool":
            wrong, offset, right = [json.loads(m["content"]) for m in messages[-3:]]
            assert not wrong["ok"] and not offset["ok"] and right["ok"], (
                wrong, offset, right, provider.await_count, fetch_enabled,
            )
            assert "离线页面正文" in str(right)
            return ChatCompletionMessage(role="assistant", content=summary)
        attempts = [
            {"target": "https://example.org/other"},
            {"target": url, "offset": 500},
            {"target": url},
        ]
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": f"read-{idx}", "type": "function", "function": {
                    "name": "web_fetch", "arguments": json.dumps(args),
                }}
                for idx, args in enumerate(attempts)
            ],
        })

    request = f"后台用工具[web_fetch] 摘要：{url}"
    args = {"goal": "摘要", "tools": ["web_fetch"]}
    if kind == "project":
        reader = {"name": "阅读", "goal": "读取公开网页", "tools": ["web_fetch"]}
        child = {"name": "汇总", "goal": "汇总网页结果", "depends_on": ["阅读"]}
        for bad in (reader, {**reader, "target": "w1"},
                    {**reader, "target": url, "query": "不能改成搜索"}):
            with pytest.raises(ToolError):
                task_policy.project_definition(json.dumps([bad, child]))
        with pytest.raises(ToolError, match="不能同时联网"):
            task_policy.project_definition(json.dumps([
                {**reader, "target": url},
                {**child, "depends_on": [], "file_ref": "sandbox:inbox/notes.txt"},
            ]))
        request = _project_message([{**reader, "target": url, "tools": ["web"]}, child])
        args = {"goal": "整理原文"}
    inbox = background_tasks.DateTaskInbox(
        tmp_path, owner, 1, request,
        datetime.now(timezone.utc), AsyncMock(return_value=True),
        complete=complete, web_scope=scope,
    )
    for invalid in ("w1", "http://127.0.0.1/local", "https://name:pw@example.com"):
        assert not replace(inbox, text=f"后台用工具[web_fetch] 摘要：{invalid}").goal
    with pytest.raises(ToolError, match="未获准读取网页"):
        await inbox.propose(args)
    fetch_enabled = True
    await inbox.propose(args)
    assert inbox.preview and url in inbox.preview
    provider.assert_not_awaited()
    confirmation = replace(inbox, text=inbox.preview.split("发送：")[1], source=2)
    fetch_enabled = False
    assert "没有可确认" in await confirmation.confirm()
    fetch_enabled = True
    assert "已排队" in await confirmation.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    assert provider.await_count == int(mode != "skipped")
    if mode != "skipped":
        assert json.loads(scope.ledger.read_text())["flags"]["web_used"] == 1
    assert summary not in str(await inbox.manage({"action": "list"}))
    with pytest.raises(ToolError, match="本人私聊"):
        await inbox.manage({"action": "result", "id": "t1"})
    native = replace(inbox, text="/后台任务 结果 t1", source=3)
    result = await native.command()
    assert (summary in result) is (mode == "normal")
    assert "假装已读" not in result
    if mode == "normal":
        fetch_enabled = False
        assert not await native.result_is_current()
        assert summary not in await native.command()



@pytest.mark.usefixtures("platform")
def test_project_qq_toolset_names_bind_exact_existing_grants() -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        task_policy,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    root = {"name": "读取", "goal": "摘取资料"}
    follow = {"name": "整理", "goal": "整理成果", "depends_on": ["读取"]}
    url = "https://example.com/notes"
    file_ref = "sandbox:inbox/notes.txt"
    cases = (
        ({"tools": ["web"], "query": "发布说明"}, ["web_search"]),
        ({"tools": ["web"], "target": url}, ["web_fetch"]),
        (
            {"tools": ["web_fetch", "web_search", "toolbox"],
             "query": "发布说明", "target": url},
            ["toolbox", "web_fetch", "web_search"],
        ),
        ({"tools": ["computer"], "file_ref": file_ref}, []),
    )
    for request, normalized in cases:
        result = task_policy.project_definition(
            json.dumps([{**root, **request}, follow])
        )
        assert result[0]["tools"] == normalized and result[1]["tools"] == []
        assert task_policy.project_definition(json.dumps(result)) == result

    invalid = (
        {"tools": ["web"]},
        {"tools": ["web"], "query": "发布说明", "target": url},
        {"tools": ["web"], "target": "w1"},
        {"tools": ["web", "toolbox"], "query": "发布说明"},
        {"tools": ["computer"]},
        {"tools": ["computer"], "file_ref": "sandbox:inbox/code.py"},
        {"tools": ["computer"], "file_ref": file_ref, "depends_on": ["整理"]},
    )
    for request in invalid:
        with pytest.raises(ToolError):
            task_policy.project_definition(
                json.dumps([{**root, **request}, follow])
            )
    with pytest.raises(ToolError):
        task_policy.project_definition(json.dumps([
            {**root, "tools": ["web"], "target": url},
            {**follow, "tools": ["computer"], "file_ref": file_ref, "depends_on": []},
        ]))


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize(
    "mode", [
        "success", "chart", "to_csv", "pdf", "image", "revoked", "wrong_output",
        "no_receipt",
        "mismatched_file",
    ],
)
async def test_confirmed_background_file_kit_reuses_qq_computer(  # noqa: C901, PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram import file_grants
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import artifacts
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks as tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.private.computer import telegram_inbox_scope
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    owner = _scope("57")
    permit = AsyncMock(return_value=True)
    source = '后台用工具[computer_do] 转换表格：{"capability":"doc.csv_to_xlsx",' \
        '"args":{"path":"sandbox:inbox/report.csv"}}'
    capability, ext = {
        "chart": ("data.chart", ".png"),
        "to_csv": ("doc.xlsx_to_csv", ".csv"),
        "pdf": ("pdf.extract_pages", ".pdf"),
        "image": ("image.strip_exif", ".png"),
    }.get(mode, ("doc.csv_to_xlsx", ".xlsx"))
    input_ext = {"to_csv": "xlsx", "pdf": "pdf", "image": "jpg"}.get(mode, "csv")
    ref = f"sandbox:inbox/report.{input_ext}"
    source = source.replace("doc.csv_to_xlsx", capability).replace(
        "sandbox:inbox/report.csv", ref,
    )
    if mode == "pdf":
        source = source.replace('"args":{', '"args":{"pages":"1-3,5",')
    if mode in {"success", "pdf"}:
        source = source.replace("[computer_do]", "[computer]")
    if mode == "to_csv":
        kit = source.split("：", 1)[1]
        assert file_grants.approved_telegram_file_kit(kit) is None
        assert file_grants.approved_telegram_file_kit(kit, allow_excel=True) is not None
    inbox = tasks.DateTaskInbox(
        tmp_path, owner, 1, source, datetime.now(timezone.utc), permit,
        workspace_allowed=AsyncMock(return_value=True), computer_allowed=permit,
    )

    async def execute(name: str, args: dict[str, Any], **scope: Any) -> dict[str, Any]:
        assert name == "computer_do" and args["capability"] == capability
        assert scope["telegram_scope"] == owner
        assert await scope["before_attempt"]() and await scope["before_execute"]()
        assert args["args"]["path"] == ref
        if mode == "pdf":
            assert args["args"]["pages"] == "1-3,5"
        output = args["args"]["output"]
        assert output.startswith("out/background-") and output.endswith(ext)
        if mode == "revoked":
            permit.return_value = False
        elif mode == "wrong_output":
            output = "out/old.xlsx"
        scope["record_run_receipt"](None if mode == "no_receipt" else {
            "workspace": telegram_inbox_scope(owner), "status": "ok",
            "exit_code": 0, "run_id": "one",
            "network": {"allowed": False, "enforced": True},
            "files": [{"path": output, "created": True, "size": 3, "kind": "other"}],
        })
        return {"ok": True, "files": [{"ref": f"sandbox:{output}", "new": True}]}

    saved_bytes = b"mismatch" if mode == "mismatched_file" else b"abc"
    file_read = AsyncMock(return_value=(saved_bytes, "other", f"generated{ext}"))
    monkeypatch.setattr(artifacts, "_read_workspace_for_send", file_read)
    computer = AsyncMock(side_effect=execute)
    monkeypatch.setattr(tasks, "execute_computer_tool", computer)
    for invalid in (
        source.replace(capability, "dev.run_python"),
        source.replace("sandbox:inbox/", "sandbox:out/"),
        source.replace('"args":{', '"args":{"output":"other.xlsx",'),
    ):
        assert replace(inbox, text=invalid).goal is None
    for bad in (
        '{"action":"list"}',
        '{"action":"info","action":"info"}',
        '{"action":"info","args":{}}',
        '{"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:out/data.csv"}}',
    ):
        assert replace(inbox, text=f"后台用工具[computer] 转换表格：{bad}").goal is None
    approved = {"goal": "转换表格", "tools": ["computer_do"]}
    await inbox.propose(approved)
    assert inbox.preview and ref in inbox.preview
    assert "不联网、不改原文件" in inbox.preview
    computer.assert_not_awaited()
    confirmation = replace(inbox, text=inbox.preview.split("发送：")[1], source=2)
    assert "没有可确认" in await replace(confirmation, computer_allowed=None).confirm()
    assert "已排队" in await confirmation.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    computer.assert_awaited_once()
    permit.return_value = True
    receipt = replace(inbox, text="/后台任务 结果 t1", source=3)
    response = await receipt.command()
    assert ("已生成文件：sandbox:out/background-" in response) is (
        mode in {"success", "chart", "to_csv", "pdf", "image"}
    )
    assert "out/old.xlsx" not in response
    if mode in {"no_receipt", "mismatched_file"}:
        assert "已完成" not in response
    with pytest.raises(ToolError, match="本人私聊"):
        await inbox.manage({"action": "result", "id": "t1"})

    request = replace(inbox, text="/后台任务 附件 t1", source=4)
    artifact = await request.artifact("t1")
    expected_output = mode in {"success", "chart", "to_csv", "pdf", "image"}
    assert (artifact is not None) is expected_output
    assert ("取回文件：/后台任务 附件 t1" in response) is (artifact is not None)
    assert await replace(request, key=_scope("58")).artifact("t1") is None
    assert await replace(request, text="/后台任务 结果 t1").artifact("t1") is None
    permit.return_value = False
    assert await request.artifact("t1") is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize(
    "mode", ["success", "csv_output", "changed", "revoked", "pdf_project"],
)
async def test_project_qq_file_kit_uses_only_direct_dependency_artifact(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    import json
    from dataclasses import replace
    from hashlib import sha256

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import artifacts
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks as tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    size = len(b"xls")
    capability = "doc.xlsx_to_csv" if mode == "csv_output" else "doc.csv_to_xlsx"
    source_ext, output_ext = (
        ("xlsx", "csv") if mode == "csv_output" else ("csv", "xlsx")
    )
    source_ref = f"sandbox:inbox/sales.{source_ext}"
    workbook = f"sandbox:out/background-0123456789abcdef.{output_ext}"
    chart = "sandbox:out/background-1111111111111111.png"
    members = [{
        "name": "表格", "goal": "转换报表", "tools": ["computer"],
        "file_kit": {"capability": capability, "args": {"path": source_ref}},
    }, {
        "name": "图表", "goal": "画图", "tools": ["computer"], "depends_on": ["表格"],
        "file_kit": {
            "capability": "data.chart", "args": {"y": ["sales"]}, "from": "表格",
        },
    }]
    if mode == "pdf_project":
        members.append({
            "name": "选页", "goal": "保留指定页", "tools": ["computer"],
            "file_kit": {
                "capability": "pdf.extract_pages",
                "args": {"path": "sandbox:inbox/source.pdf", "pages": "1-3,5"},
            },
        })
    spec = json.dumps(members, ensure_ascii=False)
    model = AsyncMock()
    permit = AsyncMock(return_value=True)
    inbox = tasks.DateTaskInbox(
        tmp_path, _scope("57"), 1, f"后台项目：{spec}\n制作销售图",
        datetime.now(timezone.utc),
        AsyncMock(return_value=True), complete=model,
        workspace_allowed=AsyncMock(return_value=True), computer_allowed=permit,
    )
    assert inbox.goal and inbox.project
    assert not replace(
        inbox, text=inbox.text.replace('"from": "表格"', '"from": "他人"'),
    ).project
    assert not replace(
        inbox, text=inbox.text.replace(
            '"y": ["sales"]', '"path": "sandbox:out/other.xlsx"',
        ),
    ).project
    await inbox.propose({"goal": inbox.goal})
    assert inbox.preview and "仅取依赖 表格 的新产物" in inbox.preview
    assert source_ref in inbox.preview
    confirmation = replace(inbox, text=inbox.preview.split("发送：")[-1], source=2)
    assert "没有可确认" in await replace(confirmation, computer_allowed=None).confirm()

    def proof(ref: str) -> dict[str, Any]:
        return {
            "ref": ref, "size": size, "kind": "other",
            "digest": sha256(b"xls").hexdigest(),
        }

    async def execute(kit: dict[str, Any]) -> dict[str, Any]:
        if kit["capability"] == "pdf.extract_pages":
            assert mode == "pdf_project" and kit["args"] == {
                "path": "sandbox:inbox/source.pdf", "pages": "1-3,5",
            }
            pdf = "sandbox:out/background-2222222222222222.pdf"
            return {"status": "done", "artifact": proof(pdf)}
        if kit["capability"] == capability:
            return {"status": "done", "artifact": proof(workbook)}
        assert kit["args"]["path"] == workbook
        return {"status": "done", "artifact": proof(chart)}

    process = AsyncMock(side_effect=execute)
    monkeypatch.setattr(tasks.DateTaskInbox, "_execute_file_kit", process)

    async def read(
        _workspace: str, ref: str, *, max_bytes: int,
    ) -> tuple[bytes, str, str]:
        assert ref == workbook and max_bytes == size
        if mode == "revoked":
            permit.return_value = False
        return (b"xxx" if mode == "changed" else b"xls"), "other", f"file.{output_ext}"

    monkeypatch.setattr(artifacts, "_read_workspace_for_send", read)
    assert "已排队" in await confirmation.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    finished = mode in {"success", "csv_output", "pdf_project"}
    assert process.await_count == (2 if finished else 1) + int(mode == "pdf_project")
    model.assert_not_awaited()
    permit.return_value = True
    result = await replace(inbox, text="/后台任务 结果 t1", source=3).command()
    assert ("图表：已生成经核验的文件" in result) is finished
    assert ("选页：已生成经核验的文件" in result) is (mode == "pdf_project")
    if mode == "pdf_project":
        await _verify_project_attachment_claims(inbox, result, permit)


async def _verify_project_attachment_claims(
    inbox: Any, result: str, permit: Any,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    choices = [
        line.split()[-1] for line in result.splitlines() if line.startswith("取回 ")
    ]
    assert choices == ["1", "2", "3"]
    pdf_choice = next(
        line.split()[-1] for line in result.splitlines() if ".pdf：" in line
    )
    assert await replace(inbox, text="/后台任务 附件 t1").artifact("t1") is None
    assert await replace(inbox, text="/后台任务 附件 t1 6").artifact("t1") is None
    claimed = replace(inbox, text=f"/后台任务 附件 t1 {pdf_choice}")
    proof = await claimed.artifact("t1")
    assert proof is not None and proof["ref"].endswith(".pdf")
    assert await replace(claimed, key=_scope("58")).artifact("t1") is None
    permit.return_value = False
    assert await claimed.artifact("t1") is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("entry", ["immediate", "project", "scheduled"])
@pytest.mark.parametrize("combined", [False, True])
async def test_fixed_private_notes_query_through_three_worker_entries(  # noqa: C901, PLR0915
    tmp_path: Path, entry: str, monkeypatch: pytest.MonkeyPatch, *, combined: bool,
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
        delivery,
        reminders,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.notes import (
        run_scoped_notes,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        organizer as private_organizer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        tasks as private_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    owner, neighbor = _scope("39"), _scope("40")
    now = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)
    due = datetime.fromisoformat("2026-12-07 16:20")
    for scope, text, mid in (
        (owner, "棋谱：在周日复盘", 1),
        (owner, "无关私事，不可读取", 2),
        (neighbor, "棋谱：隔离的另一份笔记", 1),
    ):
        run_scoped_notes(tmp_path, scope, {"action": "add", "content": text}, now, mid)
    selected = ["notes", "toolbox", "todos", "schedules"] if combined else ["notes"]
    request_tools = ",".join(selected)
    if combined:
        assert provision_telegram_private_agenda(tmp_path, owner, (
            TelegramAgendaItem(1, "task", "复盘两局", None, done=False),
            TelegramAgendaItem(2, "task", "无关私事", None, done=True),
        ))
    summary = "棋谱安排在周日复盘。"
    allow = AsyncMock(return_value=True)

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        offered = {tool["function"]["name"] for tool in tools}
        if "notes" not in offered:
            assert "成员已验证" in str(messages)
            return ChatCompletionMessage(role="assistant", content=summary)
        assert not {"web_search", "computer_files"}.intersection(offered)
        if messages[-1]["role"] == "tool":
            if combined:
                todo, preview, calc, allowed = (
                    json.loads(row["content"]) for row in messages[-4:]
                )
                assert todo["result"]["todos"] == [{"content": "复盘两局"}]
                assert preview["result"]["preview"]
                assert calc["result"]["result"] == 4  # noqa: PLR2004
            else:
                denied, allowed = (json.loads(row["content"]) for row in messages[-2:])
                assert not denied["ok"]
            assert allowed["ok"]
            note, = allowed["result"]["notes"]
            assert note["content"] == "棋谱：在周日复盘"
            assert "隔离的" not in str(messages) and "无关私事" not in str(messages)
            content = "成员已验证" if entry == "project" else summary
            return ChatCompletionMessage(role="assistant", content=content)
        assert set(selected) <= offered
        calls = [
            ("todos", {"action": "list"}),
            ("schedules", {"action": "preview", "in_minutes": 15}),
            ("toolbox", {"op": "calc", "expression": "2+2"}),
        ] if combined else [("notes", {"action": "search", "keyword": "私事"})]
        calls.append(("notes", {"action": "search", "keyword": "棋谱"}))
        return ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [
                {"id": str(cid), "type": "function", "function": {
                    "name": name, "arguments": json.dumps(args),
                }}
                for cid, (name, args) in enumerate(calls)
            ],
        })

    notes_root = lambda: tmp_path  # noqa: E731 - dynamic authorization source
    if entry == "scheduled":
        wire = AsyncMock(return_value="900")
        monkeypatch.setattr(
            delivery.TelegramTextOutbound, "send_guarded_private_text", wire,
        )
        monkeypatch.setattr(reminders, "_scheduled_agent_enabled", lambda: True)
        monkeypatch.setattr(private_organizer, "_schedule_settings", ScheduleSettings)
        created = reminders.handle_telegram_private_reminder(
            tmp_path, owner,
            f"/提醒 到点委派[{request_tools}] 棋谱 | 一次 2026-12-07 16:20 | 棋谱",
            20, now, worker_enabled=True, notes_enabled=True, agenda_enabled=combined,
        )
        assert "已安排" in created and "关键词" in created
        edited = reminders.handle_telegram_private_reminder(
            tmp_path, owner, "/提醒 改内容 1 | 私事", 21, now,
        )
        assert "不能直接改" in edited
        bot: Any = SimpleNamespace(self_id="39")
        assert await reminders.dispatch_telegram_private_reminders(
            tmp_path, owner, bot, due, allow,
            complete=complete, tasks_root=notes_root, notes_root=notes_root,
            agenda_root=notes_root if combined else None,
        ) == 1
        wire.assert_awaited_once()
        assert wire.await_args is not None
        assert wire.await_args.args[0].text == summary
        return

    if entry == "project":
        text = _project_message([
            {"name": "查笔记", "goal": "查相关笔记",
             "tools": selected, "notes_keyword": "棋谱"},
            {"name": "汇总", "goal": "整理已验证结果", "depends_on": ["查笔记"]},
        ])
        request = {"goal": "整理原文"}
    else:
        text = f"后台用工具[{request_tools}] 整理棋谱：棋谱"
        request = {"goal": "整理棋谱", "tools": selected}
    inbox = background_tasks.DateTaskInbox(
        tmp_path, owner, 10, text, now, allow, complete=complete, notes_root=notes_root,
        agenda_root=tmp_path if combined else None,
    )
    await inbox.propose(request)
    assert inbox.preview is not None
    assert "棋谱" in inbox.preview and "只读" in inbox.preview
    confirm = replace(inbox, text=inbox.preview.split("发送：")[1], source=11)
    assert "没有可确认" in await replace(confirm, notes_root=None).confirm()
    if combined:
        assert "待办" in inbox.preview and "定时时间预览" in inbox.preview
        assert "没有可确认" in await replace(confirm, agenda_root=None).confirm()
    assert "已排队" in await confirm.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 2)
    result = replace(inbox, text="/后台任务 结果 t1", source=12)
    assert summary not in str(await inbox.manage({"action": "list"}))
    assert summary in await result.command()
    assert summary not in await replace(result, notes_root=None).command()
    if combined:
        assert summary not in await replace(result, agenda_root=None).command()


@pytest.mark.usefixtures("platform")
def test_personal_read_grants_exclude_network_files_and_duplicates() -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        reminders,
        task_policy,
        worker_tools,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    for combo in worker_tools.PERSONAL_WORKER_GRANTS:
        action = "到点委派[" + ",".join(reversed(combo)) + "]"
        assert reminders._WORKER_ACTION_TOOLS[action] == combo
        task = {"preset": "summarize", "source_text": "棋谱", "toolsets": list(combo)}
        assert task_policy.confirm_toolsets(
            task, workspace_allowed=False, notes_allowed=True, todos_allowed=True,
        ) == combo
    for forbidden in ("web_search", "web_fetch", "computer_files", "run_code", "notes"):
        names = sorted(["notes", forbidden])
        assert reminders._recorded_worker_tools(names) is None
        assert task_policy.confirm_toolsets(
            {"preset": "summarize", "source_text": "棋谱", "toolsets": names},
            workspace_allowed=True, web_allowed=True, notes_allowed=True,
        ) is None
        with pytest.raises(ToolError):
            task_policy.project_definition(json.dumps([
                {"name": "查", "goal": "整理", "tools": names, "notes_keyword": "棋谱"},
                {"name": "总", "goal": "复盘", "depends_on": ["查"]},
            ]))


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("kind", ["single", "project", "scheduled", "missing"])
async def test_exact_web_pair_runs_through_qq_worker(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    from dataclasses import replace

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
        worker_tools,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        update_telegram_background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.web_scope import (
        telegram_private_web_scope,
    )
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks
    from src.plugins.yawn_core.yawn_agent.web_search import client, policy

    owner = _scope("39")
    allowed = AsyncMock(return_value=True)
    monkeypatch.setattr(policy, "STATE_DIR", tmp_path / "web")
    monkeypatch.setattr(
        policy, "load_settings", lambda: policy.WebSearchSettings(fetch_enabled=True)
    )
    monkeypatch.setattr(client, "find_api_key", lambda: "test-only")
    query = "离线资料"
    url = "https://example.com/releases"
    hit = client.SearchHit("资料", "https://example.com/other", "搜索证据")
    search = AsyncMock(return_value=client.SearchResponse(query, (hit,), 1, 0))
    fetch = AsyncMock(return_value=client.FetchedPage(url, "原文", "网页证据", 0))
    monkeypatch.setattr(
        client, "DeepSeekWebClient", lambda: MagicMock(search=search, fetch=fetch)
    )
    summary = "已对照两项资料"
    names = ("toolbox", "web_fetch", "web_search")
    values = {"query": query, "target": url}
    source = json.dumps(values, ensure_ascii=False)
    for bad in (
        '{"query":"a","query":"b"}', '{"query":"a"}',
        json.dumps({**values, "extra": "x"}),
        json.dumps({**values, "target": "http://127.0.0.1"}),
    ):
        assert worker_tools.worker_web_targets(names, bad) is None
    for other in ("notes", "todos", "computer_files"):
        assert worker_tools.worker_web_targets((other, *names[1:]), source) is None

    async def complete(messages: Any, tools: Any, **_kw: Any) -> Any:
        projected = {item["function"]["name"]: item["function"] for item in tools}
        if "web_search" not in projected:
            assert kind == "project" and set(projected) == {"finish"}
            return ChatCompletionMessage(role="assistant", content=summary)
        assert set(names) <= projected.keys()
        if messages[-1]["role"] == "tool":
            return ChatCompletionMessage(role="assistant", content=summary)
        calls = []
        for name, field in (("web_search", "query"), ("web_fetch", "target")):
            props = projected[name]["parameters"]["properties"]
            assert set(props) == {field} and props[field]["enum"] == [values[field]]
            if kind == "missing" and name == "web_fetch":
                continue
            calls.append({"id": name, "type": "function", "function": {
                "name": name, "arguments": json.dumps({field: values[field]}),
            }})
        return ChatCompletionMessage.model_validate({
            "role": "assistant", "tool_calls": calls,
        })

    scope = telegram_private_web_scope(owner, 8, allowed)
    assert scope is not None
    request = f"后台用工具[web_search,web_fetch,toolbox] 对照：{source}"
    approved: dict[str, Any] = {"goal": "对照", "tools": list(names)}
    if kind == "project":
        request = _project_message([
            {"name": "查资料", "goal": "对照", "tools": list(names), **values},
            {"name": "整理", "goal": "整理结果", "depends_on": ["查资料"]},
        ])
        approved = {"goal": "整理原文"}
    inbox = background_tasks.DateTaskInbox(
        tmp_path, owner, 1, request, datetime.now(timezone.utc),
        current=allowed, complete=complete, web_scope=scope,
    )
    if kind in {"scheduled", "missing"}:
        result = await background_tasks.run_scheduled_text_worker(
            inbox, title="定时对照", goal=source, toolsets=names,
        )
        assert result == (None if kind == "missing" else summary)
    else:
        await inbox.propose(approved)
        assert inbox.preview and url in inbox.preview and query in inbox.preview
        assert not search.await_count and not fetch.await_count
        confirm = replace(inbox, text=inbox.preview.split("发送：")[1], source=2)
        assert "已排队" in await confirm.confirm()
        await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 3)
        record = update_telegram_background_tasks(inbox.root, owner, dict)
        assert record["tasks"][-1]["status"] == "done"

    search.assert_awaited_once()
    assert fetch.await_count == (0 if kind == "missing" else 1)


def test_project_access_parses_declaration_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import task_policy

    parse = Mock(wraps=task_policy.project_definition)
    monkeypatch.setattr(task_policy, "project_definition", parse)
    row = {"preset": task_policy.PROJECT_PRESET, "project_spec": ""}
    assert task_policy.confirm_toolsets(row, workspace_allowed=False) == ()
    parse.assert_called_once_with("")
    # 损坏的记录不得在列表暴露摘要，也不复用上一次的授权。
    row["project_spec"] = "["
    assert task_policy.task_access(row).restricted
    assert task_policy.confirm_toolsets(row, workspace_allowed=True) is None
