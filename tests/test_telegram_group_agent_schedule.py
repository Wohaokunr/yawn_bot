"""An Agent proposal, an explicit native confirmation and real reminder storage.

SQLite and a synthetic Telegram transport only: no scheduler thread or network.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import (
    GROUP_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_transport import TELEGRAM_ID, core, request_adapter

__all__ = ["capture_db", "core"]


def _message(  # noqa: PLR0913 - vary authenticated message dimensions independently
    text: str,
    *,
    receipt: int | None = None,
    uid: int = TELEGRAM_ID,
    room: int = GROUP_ID,
    author: int = 600,
    forwarded: bool = False,
    mid: int | None = None,
) -> Any:
    data = _group_update(text)
    msg = data["message"]
    msg["chat"]["id"] = room
    msg["from"]["id"] = uid
    msg["message_id"] = mid or (receipt + 1 if receipt else 11)
    if forwarded:
        msg["forward_date"] = 1
    if receipt is not None:
        quote = _group_update("预览")["message"]
        quote["chat"]["id"] = room
        quote["from"].update(id=author, is_bot=True)
        quote["message_id"] = receipt
        msg["reply_to_message"] = quote
    return Event.parse_event(data)


@pytest_asyncio.fixture
async def harness(capture_db: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from src.plugins.yawn_core import telegram_reminder
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule_tools as bridge,
    )
    from src.plugins.yawn_core.yawn_agent.schedule.policy import ScheduleSettings

    _, db, models, _ = capture_db
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    async with db.begin():
        conn = await db.connection()
        await conn.run_sync(bridge.ScheduledReminder.__table__.create)
        await conn.run_sync(bridge.AgentScheduledTask.__table__.create)
    adapter, bot = _bot()
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv(bridge.SWITCH, "1")
    monkeypatch.setattr(bridge, "get_session", factory)
    monkeypatch.setattr(bridge.reminder, "get_session", factory)
    monkeypatch.setattr(bridge.reminder, "get_bots", lambda: {bot.self_id: bot})
    monkeypatch.setattr(bridge, "load_settings", ScheduleSettings)
    monkeypatch.setattr(bridge, "_pending", {})
    monkeypatch.setattr(bridge.reminder.scheduler, "add_job", Mock())
    monkeypatch.setattr(bridge.reminder.scheduler, "remove_job", Mock())
    roles = {"actor": "administrator"}
    sent: list[str] = []
    receipts: list[int] = []

    async def transport(req: Request) -> Response:
        api = req.url.path.rsplit("/", 1)[-1]
        args = req.json
        if api == "getChatMember":
            result = _get_member_payload(roles["actor"], int(args["user_id"]))
        else:
            assert api == "sendMessage" and int(args["chat_id"]) == GROUP_ID
            sent.append(args["text"])
            receipts.append(100 + len(sent))
            result = _group_update(args["text"])["message"]
            result["message_id"] = receipts[-1]
            result["from"].update(id=600, is_bot=True)
        return Response(200, content=json.dumps({"result": result}))

    monkeypatch.setattr(adapter, "request", request_adapter(transport))
    event = _message("请帮我在本群设置提醒")
    incoming = bridge.incoming_from_telegram(event)
    assert incoming is not None
    ports = bridge.schedule_bindings(
        bot=bot,
        event=event,
        incoming=incoming,
        group_id=-8,
        user_id=-5,
        bot_id=-4,
        allowed=AsyncMock(return_value=True),
    )
    ctx: Any = SimpleNamespace(actor_user_id=-5, group_id=-8, session=db)

    async def call(name: str, **args: Any) -> Any:
        return (await ports[name].execute(args, ctx)).result

    async def confirm(receipt: int) -> str:
        event = _message("/定时提醒@YawnBot 确认", receipt=receipt)
        assert telegram_reminder._matches(bot, event)
        await telegram_reminder._handle(bot, event, db)
        return sent[-1]

    return SimpleNamespace(**locals())


@pytest.mark.asyncio
async def test_shared_schedule_to_real_reminder_delivery_and_crud(harness: Any) -> None:
    h = harness
    once = {
        "kind": "once",
        "delay_minutes": 30,
        "mode": "notify",
        "instruction": "交书",
        "title": "图书馆",
    }
    preview = await h.call("schedule_task", dry_run=True, **once)
    assert preview["dry_run"] and not h.sent and "交书" in preview["preview"]
    actual = await h.call("schedule_task", **once)
    assert actual["executed"] is False and actual["requires_user_confirmation"]
    assert h.sent and "图书馆" in h.sent[-1] and "交书" in h.sent[-1]
    assert await h.db.scalar(select(h.bridge.ScheduledReminder.id)) is None
    receipt = h.receipts[-1]
    for forged in (
        _message("确认", receipt=receipt, uid=301),
        _message("确认", receipt=receipt, room=-2000),
        _message("确认", receipt=receipt, author=601),
        _message("确认", receipt=receipt - 1),
        _message("确认", receipt=receipt, forwarded=True),
        _message("确认", receipt=receipt, mid=receipt),
    ):
        assert "请本人" in await h.bridge.confirm_group_schedule(
            h.bot, forged, h.db, (-5, -8)
        )
    assert "已创建本群提醒 [1]" in await h.confirm(receipt)
    assert "请本人" in await h.confirm(receipt)
    row = await h.db.get(h.bridge.ScheduledReminder, 1)
    assert (row.group_id, row.creator_user_id) == (-8, -5)
    assert row.message_segments == [
        {"type": "text", "data": {"text": "交书"}, "telegram_bot_id": "600"}
    ]
    assert await h.bridge.reminder._deliver_reminder(1, force=False) == "success"
    assert h.sent[-1] == "交书"
    tasks = await h.call("list_scheduled_tasks")
    assert [item["title"] for item in tasks["tasks"]] == ["图书馆"]
    await h.call(
        "update_scheduled_task",
        action="edit",
        task_id=1,
        instruction="还书",
        kind="weekly",
        weekdays=[1, 3],
        times=["09:00"],
    )
    assert "已修改" in await h.confirm(h.receipts[-1])
    await h.db.refresh(row)
    assert (
        row.cron_expression == "0 9 * * mon,wed"
        and row.message_segments[0]["data"]["text"] == "还书"
    )
    assert "已停用" not in str(
        await h.call("update_scheduled_task", action="pause", task_id=1)
    )
    assert "已停用" in await h.confirm(h.receipts[-1])
    await h.call("update_scheduled_task", action="resume", task_id=1)
    assert "已启用" in await h.confirm(h.receipts[-1])
    await h.call("cancel_scheduled_task", task_id=1)
    assert "已删除" in await h.confirm(h.receipts[-1])
    assert (await h.call("list_scheduled_tasks"))["tasks"] == []


@pytest.mark.asyncio
async def test_shared_schema_restrictions_current_scope_and_revocation(
    harness: Any,
) -> None:
    h = harness
    valid = {
        "instruction": "读书",
        "kind": "daily",
        "mode": "notify",
        "times": ["08:00"],
    }
    for fields in (
        {"mode": "unsupported"},
        {"deliver_to": "private"},
        {"kind": "interval", "every_minutes": 20},
        {"mention_all": True},
        {"times": ["08:30", "17:45"]},
        {"start_at": "2029-06-02 09:00"},
    ):
        with pytest.raises(ValueError):
            await h.call("schedule_task", **(valid | fields))
    assert h.sent == [] and "interval" in h.ports["schedule_task"].options["kind"]
    test_rows = [
        (-8, -5, "601"),
        (-8, -3, "600"),
        (GROUP_ID, TELEGRAM_ID, "600"),
        (-8, -5, None),
    ]
    async with h.factory.begin() as db:
        for group, owner, bot in test_rows:
            db.add(
                h.bridge.ScheduledReminder(
                    group_id=group,
                    creator_user_id=owner,
                    name="隔离数据",
                    target_type="group",
                    schedule_type="recurring",
                    cron_expression="0 8 * * *",
                    message_segments=[
                        {
                            "type": "text",
                            "data": {"text": "测试"},
                            "telegram_bot_id": bot,
                        }
                    ],
                )
            )
    assert (await h.call("list_scheduled_tasks"))["tasks"] == []
    for task_id in range(1, 5):
        with pytest.raises(ValueError, match="没有找到"):
            await h.call("cancel_scheduled_task", task_id=task_id)
    await h.call("schedule_task", **valid)
    receipt = h.receipts[-1]
    h.roles["actor"] = "member"
    assert not await h.ports["schedule_task"].available()
    reply = _message("/提醒 确认", receipt=receipt)
    assert "没有确认" in await h.bridge.confirm_group_schedule(
        h.bot, reply, h.db, (-5, -8)
    )
    h.roles["actor"] = "administrator"
    assert "请本人" in await h.confirm(receipt)
    assert (await h.call("list_scheduled_tasks"))["tasks"] == []
    cron = await h.call(
        "schedule_task",
        instruction="读书",
        mode="notify",
        kind="cron",
        cron="30 9 * * 1-5",
        dry_run=True,
    )
    assert cron["dry_run"]


@pytest.mark.asyncio
async def test_native_agent_confirmation_wake_and_manage_without_reminder_id_collision(  # noqa: PLR0915
    harness: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timedelta, timezone

    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule_wake as telegram_group_schedule_wake,
    )
    from src.plugins.yawn_core.yawn_agent.group import dialogue
    from src.plugins.yawn_core.yawn_agent.schedule import (
        runner as schedule_runner,
    )
    from src.plugins.yawn_core.yawn_agent.schedule import (
        store as schedule_store,
    )

    h = harness
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr(h.bridge, "now_beijing", lambda: now)
    monkeypatch.setattr(
        schedule_store.runtime, "active_platforms", lambda: ["telegram"]
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        schedule as tg_schedule,
    )
    from src.plugins.yawn_core.yawn_agent.schedule import execution

    monkeypatch.setattr(tg_schedule, "get_session", h.factory)
    monkeypatch.setattr(tg_schedule, "now_beijing", lambda: now)
    monkeypatch.setattr(tg_schedule, "load_settings", h.ScheduleSettings)
    monkeypatch.setattr(schedule_runner, "get_session", h.factory)
    monkeypatch.setattr(schedule_runner, "now_beijing", lambda: now)
    monkeypatch.setattr(schedule_runner, "load_settings", h.ScheduleSettings)
    monkeypatch.setattr(schedule_runner, "group_runs_today", lambda _group: 0)
    monkeypatch.setattr(schedule_runner, "record_run_usage", lambda *_args, **_kw: None)
    monkeypatch.setattr(
        telegram_group_schedule_wake, "get_bots", lambda: {h.bot.self_id: h.bot},
    )

    async def native(text: str) -> str:
        event = _message(f"/定时提醒 Agent {text}")
        await h.telegram_reminder._handle(h.bot, event, h.db)
        return h.sent[-1]

    async def complete(messages: Any, tools: Any, **_kw: Any) -> Any:
        assert not tools
        assert "到点汇报章节" in str(messages)
        return LLMToolCompletionResult(
            ChatCompletionMessage(role="assistant", content="本周读第 4 章"),
            "stop", None, None, None, None, "ok", 0,
        )

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)
    plain = {
        "kind": "daily", "times": ["08:00"], "mode": "notify", "instruction": "交书",
    }
    await h.call("schedule_task", **plain)
    assert "已创建本群提醒 [1]" in await h.confirm(h.receipts[-1])

    agent = {
        "kind": "once", "delay_minutes": 2, "mode": "agent",
        "instruction": "到点汇报章节", "title": "读书任务",
    }
    preview = await h.call("schedule_task", **agent)
    assert preview["requires_user_confirmation"] and "到点由 Agent" in h.sent[-1]
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    receipt = h.receipts[-1]
    assert "请本人" in await h.bridge.confirm_group_schedule(
        h.bot, _message("确认", receipt=receipt, uid=301), h.db, (-3, -8),
    )
    assert "已创建本群 Agent 任务 A1" in await h.confirm(receipt)
    assert "请本人" in await h.confirm(receipt)
    row = await h.db.get(h.bridge.AgentScheduledTask, 1)
    assert (row.group_id, row.bot_id, row.creator_user_id) == (-8, -4, -5)
    assert row.next_run_at == now + timedelta(minutes=2)
    assert "A1 读书任务" in await native("列表")

    # Same original registry sees both stores without conflating their IDs.
    listed = await h.call("list_scheduled_tasks")
    (regular,) = listed["tasks"]
    (agent_view,) = listed["agent_tasks"]
    assert regular["task_id"] == 1 and agent_view["ref"] == "A1"
    with pytest.raises(ValueError, match="单独使用"):
        await h.call("cancel_scheduled_task", task_id=1, ref="A1")
    with pytest.raises(ValueError, match=r"没有|未找到"):
        await h.call("update_scheduled_task", ref="A99", action="pause")
    for action, label in (("pause", "暂停"), ("resume", "恢复")):
        proposal = await h.call("update_scheduled_task", ref="A1", action=action)
        assert proposal["requires_user_confirmation"]
        assert f"{label}本群 Agent 任务 A1" in h.sent[-1]
        assert f"已{label}" in await h.confirm(h.receipts[-1])
    edit = {"kind": "once", "delay_minutes": 3, "instruction": "到点汇报章节"}
    proposal = await h.call("update_scheduled_task", ref="A1", **edit)
    assert proposal["requires_user_confirmation"]
    assert "修改本群 Agent 任务 A1" in h.sent[-1]
    assert "已修改" in await h.confirm(h.receipts[-1])
    await h.db.refresh(row)
    assert row.next_run_at == now + timedelta(minutes=3)
    assert (await h.db.get(h.bridge.ScheduledReminder, 1)).enabled

    now += timedelta(minutes=3)
    assert await schedule_runner.run_due_tasks(now=now) == 1
    assert h.sent[-1] == "本周读第 4 章"
    await h.db.refresh(row)
    assert row.last_result == execution.RESULT_SPOKE
    assert await schedule_runner.run_due_tasks(now=now) == 0

    form = {k: v for k, v in agent.items() if k != "mode"}
    form["instruction"] = "用[get_group_info] 汇报本群名称和人数"
    preview_text = await native("新建 " + json.dumps(form, ensure_ascii=False))
    assert "新建本群 Agent 任务" in preview_text
    assert "仅查询本群名称和人数" in preview_text
    assert await h.db.get(h.bridge.AgentScheduledTask, 2) is None
    assert "本群 Agent 任务 A2" in await h.confirm(h.receipts[-1])
    read_task = await h.db.get(h.bridge.AgentScheduledTask, 2)
    grant_key = telegram_group_schedule_wake.NATIVE_READ_GRANT
    assert read_task.schedule[grant_key] == "get_group_info"
    await native("新建 " + json.dumps(form, ensure_ascii=False))
    assert "已有本群 Agent 任务 A2" in await h.confirm(h.receipts[-1])
    proposal = await h.call("cancel_scheduled_task", ref="A2")
    assert proposal["requires_user_confirmation"]
    assert "取消本群 Agent 任务 A2" in h.sent[-1]
    assert "已取消" in await h.confirm(h.receipts[-1])
    assert not (await h.call("list_scheduled_tasks"))["agent_tasks"]
    assert {x["ref"] for x in (await h.call(
        "list_scheduled_tasks", include_finished=True
    ))["agent_tasks"]} == {"A1", "A2"}
    now += timedelta(minutes=2)
    assert await schedule_runner.run_due_tasks(now=now) == 0
    assert (await h.db.get(h.bridge.ScheduledReminder, 1)).enabled


@pytest.mark.asyncio
async def test_agent_interval_preview_preserves_original_rule_and_caps(
    harness: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timezone

    h = harness
    now = datetime(2026, 12, 10, 8, tzinfo=timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr(h.bridge, "now_beijing", lambda: now)
    args = {
        "mode": "agent", "kind": "interval", "every_minutes": 60,
        "start_at": "2026-12-10 10:00", "end_at": "2026-12-13 12:00",
        "window_start": "10:00", "window_end": "12:00",
        "skip_dates": ["2026-12-11"], "max_runs": 4,
        "instruction": "整理本群读书安排",
    }
    proposal = await h.call("schedule_task", **args)
    assert proposal["requires_user_confirmation"]
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    assert "已创建本群 Agent 任务 A1" in await h.confirm(h.receipts[-1])
    row = await h.db.get(h.bridge.AgentScheduledTask, 1)
    assert row.schedule["window"] == {"start": "10:00", "end": "12:00"}
    assert row.schedule["start_at"] == args["start_at"]
    assert row.schedule["end_at"] == args["end_at"]
    assert row.schedule["skip_dates"] == args["skip_dates"]
    assert row.max_runs == args["max_runs"]
    with pytest.raises(ValueError, match="高级时间规则"):
        await h.call("schedule_task", **{**args, "mode": "notify"})


@pytest.mark.asyncio
async def test_agent_schedule_duplicate_is_reused_only_for_the_same_bot(
    harness: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.schedule import store

    h = harness
    original = store.TaskDraft(
        instruction="给本群读书提示", schedule={"kind": "daily", "times": ["08:00"]},
        mode="agent", mention_creator=False,
    )
    kwargs = {
        "group_id": -8, "creator_user_id": -5, "creator_name": "Alice",
        "draft": original, "settings": h.ScheduleSettings(),
        "now": h.bridge.now_beijing(),
        "source_kind": h.bridge.TELEGRAM_AGENT_SOURCE, "match_bot_for_reuse": True,
    }
    first, reused, _ = await store.create_task(h.db, bot_id=-4, **kwargs)
    assert not reused
    other, reused, _ = await store.create_task(h.db, bot_id=-3, **kwargs)
    assert not reused and first.id != other.id
    same, reused, _ = await store.create_task(h.db, bot_id=-4, **kwargs)
    assert reused and same.id == first.id
    assert "未找到本人" in await _try_foreign_agent(h, other.id)


async def _try_foreign_agent(h: Any, foreign_id: int) -> str:
    await h.telegram_reminder._handle(
        h.bot, _message(f"/定时提醒 Agent 取消 A{foreign_id}"), h.db,
    )
    return h.sent[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "family", "target", "notice"), [
        ("web_search", False, "Python 发布说明", "只搜索一次「Python 发布说明」"),
        ("web_search", True, "Python 发布说明", "只搜索一次「Python 发布说明」"),
        ("list_group_admins", False, "查看本群管理员", "仅查询本群已授权"),
        ("list_group_members", False, "查看本群部分成员", "不显示账号 ID，只回本群"),
        ("list_group_notices", False, "回顾本群公告", "不读置顶或群历史"),
    ],
)
async def test_group_agent_read_requires_native_confirmation(
    harness: Any, tool: str, target: str, notice: str, *, family: bool,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.schedule_wake import (
        NATIVE_READ_GRANT,
    )

    h = harness
    args = {
        "kind": "once", "delay_minutes": 2,
        "instruction": (
            "用[web] " + json.dumps({"query": target}, ensure_ascii=False)
            if family else f"用[{tool}] {target}"
        ),
    }
    command = "/定时提醒 Agent 新建 " + json.dumps(args, ensure_ascii=False)
    await h.telegram_reminder._handle(h.bot, _message(command), h.db)
    assert notice in h.sent[-1]
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    assert "已创建本群 Agent 任务 A1" in await h.confirm(h.receipts[-1])
    row = await h.db.get(h.bridge.AgentScheduledTask, 1)
    assert row.instruction == f"用[{tool}] {target}"
    assert row.schedule[NATIVE_READ_GRANT] == tool


@pytest.mark.asyncio
async def test_group_schedule_combines_two_confirmed_same_group_readers(
    harness: Any,
) -> None:
    h = harness
    args = {"kind": "once", "delay_minutes": 2, "mode": "agent", "title": "群摘要"}
    for invalid in ("get_group_info,web_search", "get_group_info,get_group_info"):
        with pytest.raises(ValueError, match="请选择已支持的同群只读工具"):
            h.bridge._agent_operation({**args, "instruction": f"用[{invalid}] 摘要"})
    instruction = "用[list_group_notices,get_group_info] 给出本群摘要"
    preview = await h.call("schedule_task", **args, instruction=instruction)
    assert preview["requires_user_confirmation"]
    assert "名称和人数" in h.sent[-1] and "本群公告" in h.sent[-1]
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    assert "已创建" in await h.confirm(h.receipts[-1])
    row = (await h.db.scalars(select(h.bridge.AgentScheduledTask))).one()
    assert row.schedule[h.bridge.NATIVE_READ_GRANT] == (
        "get_group_info,list_group_notices"
    )



@pytest.mark.asyncio
async def test_schedule_one_public_input_and_multiple_group_reads_is_one_grant(
    harness: Any,
) -> None:
    h = harness
    args = {"kind": "once", "delay_minutes": 2, "mode": "agent", "title": "群摘要"}
    head = "用[list_group_notices,web_search,get_group_info,list_group_members] "
    targets = {"goal": "对照群活动与公开说明", "query": "读书活动公开安排"}
    for bad in (
        "用[web_search,web_fetch] " + json.dumps(targets, ensure_ascii=False),
        head + '{"goal":"摘要","query":"甲","query":"乙"}',
        head + json.dumps({**targets, "private_file": "not-authorized"}),
    ):
        with pytest.raises(ValueError, match="同群只读工具"):
            h.bridge._agent_operation({**args, "instruction": bad})
    instruction = head + json.dumps(targets, ensure_ascii=False)
    staged = await h.call("schedule_task", **args, instruction=instruction)
    assert staged["requires_user_confirmation"]
    disclosures = ("群公告", "部分已登记", targets["query"])
    assert all(word in h.sent[-1] for word in disclosures)
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    assert "已创建" in await h.confirm(h.receipts[-1])
    row = (await h.db.scalars(select(h.bridge.AgentScheduledTask))).one()
    assert row.schedule[h.bridge.NATIVE_READ_GRANT] == (
        "get_group_info,list_group_members,list_group_notices,web_search"
    )
    assert row.instruction == instruction


@pytest.mark.asyncio
async def test_both_public_grants_disclosed_and_persisted_with_fingerprint(
    harness: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.schedule_wake import (
        read_fingerprint,
        scheduled_read_plan,
    )

    h = harness
    data = {"goal": "核对发布说明", "query": "发布说明", "target": "https://example.com/"}
    head = "用[web_search,web_fetch,get_group_info] "
    instruction = head + json.dumps(data, ensure_ascii=False)
    plan = scheduled_read_plan(instruction)
    assert plan and plan.web_grants == (
        ("web_fetch", "target", data["target"]),
        ("web_search", "query", data["query"]),
    )
    for invalid in ({"target": "http://127.0.0.1"}, {"query": ""}, {"extra": "x"}):
        assert scheduled_read_plan(head + json.dumps({**data, **invalid})) is None
    staged = await h.call(
        "schedule_task", kind="once", delay_minutes=2, mode="agent",
        title="群摘要", instruction=instruction,
    )
    assert staged["requires_user_confirmation"]
    words = ("名称和人数", data["query"], data["target"])
    assert all(word in h.sent[-1] for word in words)
    assert "已创建" in await h.confirm(h.receipts[-1])
    row = (await h.db.scalars(select(h.bridge.AgentScheduledTask))).one()
    assert row.schedule[h.bridge.NATIVE_READ_GRANT] == plan.grant
    digest = read_fingerprint(instruction)
    assert row.schedule[h.bridge.NATIVE_READ_FINGERPRINT] == digest


@pytest.mark.asyncio
async def test_scheduled_file_and_group_reads_confirm_one_exact_grant(
    harness: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.schedule_wake import (
        NATIVE_READ_FINGERPRINT,
        read_fingerprint,
    )

    h = harness
    args = {"kind": "once", "delay_minutes": 2, "mode": "agent", "title": "本群报表"}
    kit = '{"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/report.csv"}}'
    for bad in (
        f"用[computer_do,web_search] {kit}", f"用[computer_do,computer_do] {kit}",
        f"用[computer_do,get_group_info] {kit.replace('inbox/', '../')}",
    ):
        with pytest.raises(ValueError, match="同群只读工具"):
            h.bridge._agent_operation({**args, "instruction": bad})
    instruction = f"用[list_group_notices,computer_do,get_group_info] {kit}"
    proposed = await h.call("schedule_task", **args, instruction=instruction)
    assert proposed["requires_user_confirmation"]
    assert "同一条文档消息" in h.sent[-1]
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    assert "已创建" in await h.confirm(h.receipts[-1])
    row = (await h.db.scalars(select(h.bridge.AgentScheduledTask))).one()
    assert row.schedule[h.bridge.NATIVE_READ_GRANT] == (
        "computer_do,get_group_info,list_group_notices"
    )
    assert row.schedule[NATIVE_READ_FINGERPRINT] == read_fingerprint(instruction)


@pytest.mark.asyncio
@pytest.mark.parametrize("family", [False, True])
async def test_group_page_schedule_persists_only_confirmed_fixed_target(
    harness: Any, *, family: bool,
) -> None:
    h = harness
    url = "https://example.com/reading"
    args = {
        "kind": "once", "delay_minutes": 2, "mode": "agent", "title": "读书资料",
    }
    for invalid in ("w1", "http://127.0.0.1/", "https://name:pw@example.com/"):
        with pytest.raises(ValueError, match="有效的固定搜索词或公开网址"):
            h.bridge._agent_operation(
                {**args, "instruction": f"用[web_fetch] {invalid}"}, None,
            )
    for invalid in (
        '{"query":"读书","target":"https://example.com/"}',
        '{"target":"https://example.com/","target":"https://example.org/"}',
    ):
        with pytest.raises(ValueError, match="有效的固定搜索词或公开网址"):
            h.bridge._agent_operation({**args, "instruction": f"用[web] {invalid}"})
    instruction = (
        "用[web] " + json.dumps({"target": url}) if family else f"用[web_fetch] {url}"
    )
    result = await h.call("schedule_task", **args, instruction=instruction)
    assert result["requires_user_confirmation"] and url in h.sent[-1]
    assert "不打开其他链接" in h.sent[-1]
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    assert "已创建本群 Agent 任务" in await h.confirm(h.receipts[-1])
    row = (await h.db.scalars(select(h.bridge.AgentScheduledTask))).one()
    assert row.instruction == f"用[web_fetch] {url}"
    assert row.schedule[h.bridge.NATIVE_READ_GRANT] == "web_fetch"


@pytest.mark.asyncio
@pytest.mark.parametrize("family", [False, True])
@pytest.mark.parametrize(("capability", "extension"), [
    ("doc.csv_to_xlsx", "csv"), ("doc.xlsx_to_csv", "xlsx"),
    ("pdf.extract_pages", "pdf"), ("image.strip_exif", "png"),
])
async def test_group_schedule_kit_requires_confirmation_and_fixed_inbox(
    harness: Any, capability: str, extension: str, *, family: bool,
) -> None:
    h = harness
    args = {"kind": "once", "delay_minutes": 2, "mode": "agent", "title": "报表"}
    pages = ',"pages":"1-3,5"' if extension == "pdf" else ""
    instruction = (
        f'用[computer_do] {{"capability":"{capability}",'
        f'"args":{{"path":"sandbox:inbox/sales.{extension}"{pages}}}}}'
    )
    for invalid in (
        instruction.replace("sandbox:inbox/", "sandbox:out/"),
        instruction.replace(capability, "dev.run_python"),
        instruction.replace(f".{extension}", ".txt"),
        instruction.replace('"args":{', '"args":{"output":"out/fake.xlsx",'),
    ):
        with pytest.raises(ValueError, match="本群本人入箱"):
            h.bridge._agent_operation({**args, "instruction": invalid}, None)
    if pages:
        for invalid_page_selection in (
            "", ',"pages":"0"', ',"pages":"*"',
            ',"pages":"1","pages":"2"', ',"pages":"1","password":"secret"',
        ):
            with pytest.raises(ValueError, match="本群本人入箱"):
                h.bridge._agent_operation({
                    **args,
                    "instruction": instruction.replace(pages, invalid_page_selection),
                }, None)
    if family:
        with pytest.raises(ValueError, match="本群本人入箱"):
            h.bridge._agent_operation(
                {**args, "instruction": '用[computer] {"action":"info"}'},
            )
    preview = await h.call(
        "schedule_task", **args,
        instruction=instruction.replace("computer_do", "computer", 1)
        if family else instruction,
    )
    assert preview["requires_user_confirmation"] and "新附件只回本群" in h.sent[-1]
    assert await h.db.scalar(select(h.bridge.AgentScheduledTask.id)) is None
    assert "已创建" in await h.confirm(h.receipts[-1])
    row = (await h.db.scalars(select(h.bridge.AgentScheduledTask))).one()
    assert row.instruction == instruction
    assert row.schedule[h.bridge.NATIVE_READ_GRANT] == "computer_do"


@pytest.mark.asyncio
@pytest.mark.usefixtures("harness")
@pytest.mark.parametrize("pdf", [False, True])
async def test_group_computer_proposal_is_claimed_once_by_original_admin(
    monkeypatch: pytest.MonkeyPatch, *, pdf: bool,
) -> None:
    from unittest.mock import AsyncMock

    from test_telegram_group_transport import _bot

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        file_proposals as port,
    )

    _, bot = _bot()
    scope = (-5, -8, -4)
    source = '{"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/data.csv"}}'
    expected_path = "sandbox:inbox/data.csv"
    if pdf:
        expected_path = "sandbox:inbox/data.pdf"
        source = json.dumps({
            "capability": "pdf.extract_pages",
            "args": {"path": expected_path, "pages": "1-3,5"},
        })
    room = GROUP_ID
    receipt = 24
    port._pending.clear()
    guard = AsyncMock(return_value=True)
    send = AsyncMock(return_value=receipt)
    monkeypatch.setattr(bot.adapter, "send_guarded_group_agent_text", send)
    origin = _message(f"/群电脑 提案 {source}")
    execute = AsyncMock(return_value="sent")
    monkeypatch.setattr(port, "run_group_file_kit", execute)
    monkeypatch.setenv(port.SANDBOX_FILE_PROPOSALS, "1")
    assert port._command(bot, origin) == f"提案 {source}"
    assert await port._preview(bot, origin, scope, source, guard) == ""
    assert send.await_args is not None
    assert expected_path in send.await_args.kwargs["text"]
    execute.assert_not_awaited()
    for event in (
        _message("/群电脑 确认", receipt=receipt, uid=TELEGRAM_ID + 1),
        _message("/群电脑 确认", receipt=receipt, author=601),
        _message("/群电脑 确认", receipt=receipt, room=room - 1),
        _message("/群电脑 确认", receipt=receipt + 1),
    ):
        assert "回复最新" in await port._confirm(bot, event, scope, guard)
        execute.assert_not_awaited()
    confirmation = _message("/群电脑 确认", receipt=receipt)
    assert await port._confirm(bot, confirmation, scope, guard) == ""
    execute.assert_awaited_once()
    assert execute.await_args is not None
    assert execute.await_args.kwargs["source"] == source
    assert execute.await_args.kwargs["scheduled"] is False
    assert execute.await_args.kwargs["room"] == room
    assert "回复最新" in await port._confirm(bot, confirmation, scope, guard)
    execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("harness")
@pytest.mark.parametrize("extension", ["csv", "xlsx", "pdf", "png"])
async def test_agent_file_proposal_cannot_execute_the_qq_computer(  # noqa: PLR0915
    monkeypatch: pytest.MonkeyPatch, extension: str,
) -> None:
    from unittest.mock import AsyncMock

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        file_proposals as port,
    )
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.tools import executor as tools
    from src.plugins.yawn_core.yawn_agent.tools.execution import NativeGroupReader

    _, bot = _bot()
    names = {"computer_do"}
    scope = (-5, -8, -4)
    excel = extension == "xlsx"
    ref = f"sandbox:inbox/stats.{extension}"
    capability = "doc.xlsx_to_csv" if excel else "data.chart"
    request = f"请把 {ref} 的第一张表转成 CSV" if excel else f"请把 {ref} 画成柱状图"
    args = {} if excel else {"kind": "bar"}
    if extension == "pdf":
        capability = "pdf.extract_pages"
        request = f"请把 `{ref}` 的第 1-3,5 页另存为 PDF"
        args = {"pages": "1-3,5"}
        assert not port._explicit_file_request(request.replace("1-3,5", "*"))
    if extension == "png":
        capability, request, args = "image.strip_exif", f"去掉 `{ref}` 的元数据", {}
    assert not port._explicit_file_request(f"请把 {ref}.exe 转成 Excel")
    assert not port._explicit_file_request(f"把 {ref} 作图并转成 XLSX")
    message = _message(request)
    incoming = incoming_from_telegram(message)
    assert incoming is not None
    allowed = AsyncMock(return_value=True)
    monkeypatch.setenv(port.SANDBOX_FILE_PROPOSALS, "1")
    monkeypatch.setattr(port, "_admit", AsyncMock(return_value=scope))
    preview = AsyncMock(return_value="")
    execute = AsyncMock(return_value="sent")
    monkeypatch.setattr(port, "_preview", preview)
    monkeypatch.setattr(port, "run_group_file_kit", execute)
    bindings = port.file_proposal_bindings(
        bot=bot, event=message, incoming=incoming, group_id=scope[1], user_id=scope[0],
        bot_id=scope[2], allowed=allowed, request_text=request,
    )
    reader = NativeGroupReader(
        allowed, AsyncMock(), AsyncMock(), bindings=bindings, basic_reads=False,
    )
    capabilities = BotGroupCapabilities("member", can_manage=False, actions=frozenset())
    assert not tools.build_tool_schemas(capabilities, include_names=names)
    (schema,) = tools.build_tool_schemas(
        capabilities, include_names=names, native_group=reader,
    )
    params = schema["function"]["parameters"]["properties"]
    assert params["capability"]["enum"] == [capability]
    assert ref in params["args"]["description"]
    native = port.ToolExecutionContext(
        bot, scope[1], scope[0], None, capabilities, native_group_reader=reader,
    )
    wrong = {
        "capability": capability, "args": {"path": ref.replace("stats", "foreign")},
    }
    with pytest.raises(PermissionError, match="指定的一项原 QQ 能力"):
        await bindings["computer_do"].execute(wrong, native)
    if extension == "pdf":
        with pytest.raises(PermissionError, match="指定的一项原 QQ 能力"):
            await bindings["computer_do"].execute({
                "capability": capability, "args": {"path": ref, "pages": "1"},
            }, native)
    proposed = {"capability": capability, "args": {"path": ref, **args}}
    decision = await tools.execute_tool_with_meta(
        "computer_do", proposed, context=native,
    )
    assert decision.payload["result"]["proposed"]
    assert not decision.payload["result"]["executed"]
    preview.assert_awaited_once()
    execute.assert_not_awaited()
    with pytest.raises(PermissionError):
        await tools._authorize_tool(
            "computer_do",
            port.ToolExecutionContext(bot, scope[1], scope[0], None, capabilities),
        )


@pytest.mark.asyncio
@pytest.mark.usefixtures("harness")
@pytest.mark.parametrize("outcome", ["sent", "archive", "changed", "revoked"])
async def test_send_file_proposal_pins_original_group_artifact(  # noqa: PLR0915
    monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        file_proposals as port,
    )
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.tools import executor as tools
    from src.plugins.yawn_core.yawn_agent.tools.execution import NativeGroupReader

    _, bot = _bot()
    scope = (-5, -8, -4)
    receipt = 24
    path = "inbox/资料.zip" if outcome == "archive" else "out/result.csv"
    name = path.split("/", 1)[1]
    payload = b"PK\x03\x04\xff" if outcome == "archive" else b"a,b\n"
    ref = f"sandbox:{path}"
    request = f"发送文件：`{ref}`"
    origin = _message(request)
    incoming = incoming_from_telegram(origin)
    assert incoming is not None
    port._pending.clear()
    allowlist = AsyncMock(return_value=True)
    read = AsyncMock(return_value=payload)
    send = AsyncMock(return_value=25)
    monkeypatch.setenv(port.SANDBOX_FILE_PROPOSALS, "1")
    monkeypatch.setattr(port, "_admit", AsyncMock(return_value=scope))
    monkeypatch.setattr(port, "_can_send_file", allowlist)
    client = SimpleNamespace(read_file=read)
    read.return_value = (payload, "application/octet-stream", "file")
    monkeypatch.setattr(port, "SandboxClient", lambda: client)
    monkeypatch.setattr(
        port.sandbox_policy, "require_offline_private_runner", AsyncMock(),
    )
    monkeypatch.setattr(bot.adapter, "send_guarded_group_agent_artifact", send)
    monkeypatch.setattr(
        bot.adapter, "send_guarded_group_agent_text", AsyncMock(return_value=receipt),
    )
    guard = AsyncMock(return_value=True)
    binding = port.file_proposal_bindings(
        bot=bot, event=origin, incoming=incoming, group_id=scope[1], user_id=scope[0],
        bot_id=scope[2], allowed=guard, request_text=request,
    )["send_file"]
    for invalid_path in ("inbox/../secret.zip", "out/.hidden", "workspace/data.bin"):
        wrong = f"发送文件：`sandbox:{invalid_path}`"
        wrong_incoming = incoming_from_telegram(_message(wrong))
        assert wrong_incoming is not None
        assert port.file_proposal_bindings(
            bot=bot, event=_message(wrong), incoming=wrong_incoming, group_id=scope[1],
            user_id=scope[0], bot_id=scope[2], allowed=guard, request_text=wrong,
        ) == {}
    reader = NativeGroupReader(
        guard, AsyncMock(), AsyncMock(), bindings={"send_file": binding},
        basic_reads=False, actor_scope=(scope[1], scope[0]),
    )
    caps = BotGroupCapabilities("admin", can_manage=True, actions=reader.actions)
    config = SimpleNamespace(
        tool_allowlist=["send_file"], admin_tool_daily_limit=1, admin_tool_count=0,
        tool_day=tools.now_beijing().strftime("%Y-%m-%d"),
    )
    session = SimpleNamespace(
        get=AsyncMock(return_value=config), commit=AsyncMock(),
        add=Mock(), flush=AsyncMock(), rollback=AsyncMock(),
    )
    ctx = port.ToolExecutionContext(
        None, scope[1], scope[0], session, caps, native_group_reader=reader,
    )
    (schema,) = tools.build_tool_schemas(
        caps, native_group=reader, include_names={"send_file"},
        allow_admin_tools=True, privileged_allowlist={"send_file"},
    )
    assert schema["function"]["parameters"]["properties"]["file"]["enum"] == [ref]
    assert binding.propose_only and binding.fields == {"file", "name"}
    with pytest.raises(PermissionError):
        await binding.execute({"file": ref, "name": "wrong.csv"}, ctx)
    result = await tools.execute_tool_with_meta(
        "send_file", {"file": ref, "name": name}, context=ctx,
    )
    assert result.payload["result"]["requires_user_confirmation"]
    assert config.admin_tool_count == 1
    send.assert_not_awaited()
    assert "回复最新" in await port._confirm(
        bot, _message("/群电脑 确认", receipt=receipt, uid=TELEGRAM_ID + 1),
        scope, guard,
    )
    assert "回复最新" in await port._confirm(
        bot, _message("/群电脑 确认", receipt=receipt, room=GROUP_ID - 1), scope, guard,
    )
    if outcome == "changed":
        read.return_value = (b"x,y\n", "application/octet-stream", "file")
    elif outcome == "revoked":
        allowlist.return_value = False
    confirmed = _message("/群电脑 确认", receipt=receipt)
    result_text = await port._confirm(bot, confirmed, scope, guard)
    if outcome in {"sent", "archive"}:
        assert result_text == ""
        send.assert_awaited_once()
        assert send.await_args is not None
        assert send.await_args.kwargs["chat_id"] == GROUP_ID
        assert send.await_args.kwargs["data"] == payload
        assert send.await_args.kwargs["name"] == name
        own_scope = port.group_actor_workspace(
            int(bot.self_id), GROUP_ID, TELEGRAM_ID,
            bot_key=scope[2], room_key=scope[1], actor_key=scope[0],
        )
        assert [call.args for call in read.await_args_list] == [(own_scope, path)] * 2
    else:
        assert "没有交付" in result_text
        send.assert_not_awaited()
    assert "回复最新" in await port._confirm(bot, confirmed, scope, guard)


@pytest.mark.asyncio
async def test_agent_edits_keep_qq_rule_and_rebind_only_confirmed_reads(
    harness: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timezone

    h = harness
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr(h.bridge, "now_beijing", lambda: now)
    await h.call(
        "schedule_task", mode="agent", kind="interval", every_minutes=60,
        window_start="08:00", window_end="18:00", skip_dates=["2026-12-12"],
        max_runs=7, title="汇报", instruction="用[get_group_info] 说明本群人数",
    )
    assert "已创建" in await h.confirm(h.receipts[-1])
    row = await h.db.get(h.bridge.AgentScheduledTask, 1)
    original, due = dict(row.schedule), row.next_run_at
    ref = "A1"
    with pytest.raises(ValueError, match="完整时间规则"):
        await h.call("update_scheduled_task", ref=ref, times=["09:00"])
    with pytest.raises(ValueError):
        await h.call("update_scheduled_task", ref=ref, instruction="用[run_code] 不")
    with pytest.raises(ValueError, match="正整数"):
        await h.call("update_scheduled_task", ref=ref, max_runs=0)
    preview = await h.call("update_scheduled_task", ref=ref, title="新标题")
    assert preview["requires_user_confirmation"]
    assert "仅查询本群名称和人数" in h.sent[-1]
    assert row.title == "汇报" and row.schedule == original
    assert "已修改" in await h.confirm(h.receipts[-1])
    await h.db.refresh(row)
    assert row.title == "新标题" and row.schedule == original and row.next_run_at == due
    await h.call("update_scheduled_task", ref=ref, instruction="只说早安", max_runs=6)
    assert "不调用工具" in h.sent[-1]
    assert "已修改" in await h.confirm(h.receipts[-1])
    await h.db.refresh(row)
    assert row.max_runs == 6 and row.next_run_at == due  # noqa: PLR2004
    assert row.schedule == {
        k: v for k, v in original.items()
        if k not in {h.bridge.NATIVE_READ_GRANT, h.bridge.NATIVE_READ_FINGERPRINT}
    }
    assert row.instruction == "只说早安"

    row.run_count = 4
    await h.db.commit()
    await h.call(
        "update_scheduled_task", ref=ref, kind="daily", times=["09:00"],
        instruction="用[web_search_info] 查本群配额", max_runs=2,
    )
    assert "运行次数重新计算" in h.sent[-1] and "本群搜索配置" in h.sent[-1]
    assert "已修改" in await h.confirm(h.receipts[-1])
    await h.db.refresh(row)
    assert row.run_count == 0 and row.max_runs == 2  # noqa: PLR2004
    assert row.schedule[h.bridge.NATIVE_READ_GRANT] == "web_search_info"
