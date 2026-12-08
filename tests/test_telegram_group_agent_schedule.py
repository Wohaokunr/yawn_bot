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
    from src.plugins.yawn_core.yawn_agent import telegram_group_schedule_tools as bridge
    from src.plugins.yawn_core.yawn_agent.schedule_policy import ScheduleSettings

    _, db, models, _ = capture_db
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    async with db.begin():
        conn = await db.connection()
        await conn.run_sync(bridge.ScheduledReminder.__table__.create)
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
    ports = bridge.schedule_bindings(
        bot=bot,
        event=event,
        incoming=bridge.incoming_from_telegram(event),
        group_id=-8,
        user_id=-5,
        bot_id=-4,
        allowed=AsyncMock(return_value=True),
    )
    ctx = SimpleNamespace(actor_user_id=-5, group_id=-8, session=db)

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
        {"mode": "agent"},
        {"deliver_to": "private"},
        {"kind": "interval", "every_minutes": 20},
        {"mention_all": True},
        {"times": ["08:30", "17:45"]},
        {"start_at": "2029-06-02 09:00"},
    ):
        with pytest.raises(ValueError):
            await h.call("schedule_task", **(valid | fields))
    assert h.sent == [] and "interval" not in h.ports["schedule_task"].options["kind"]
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
