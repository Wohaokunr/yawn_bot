"""用真实 NoneBot 分派、SQLite 和模拟 Telegram 请求测试提醒。"""

from __future__ import annotations

import importlib
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from nonebot.adapters.telegram.exception import ActionFailed
from nonebot.drivers import Response
from test_telegram_group_transport import (
    GROUP_ID,
    PKG,
    TELEGRAM_ID,
    _bot,
    _group_update,
)
from test_telegram_group_transport import (
    core as core,  # noqa: PLC0414 - pytest fixture
)
from test_telegram_group_transport import (
    group_harness as group_harness,  # noqa: PLC0414 - pytest fixture
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


@pytest_asyncio.fixture
async def reminders(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Any]:
    models, factory, ask, role, _reads = group_harness
    mod = importlib.import_module(PKG + "reminder")
    cls = mod.ScheduledReminder
    async with factory.begin() as db:
        conn = await db.connection()
        await conn.run_sync(cls.__table__.create)
    _, bot = _bot()
    monkeypatch.setattr(mod, "get_session", factory)
    monkeypatch.setattr(mod, "get_bots", lambda: {bot.self_id: bot})
    monkeypatch.setattr(mod.scheduler, "add_job", Mock())
    monkeypatch.setattr(mod.scheduler, "remove_job", Mock())
    role["status"] = "administrator"
    yield mod, models, factory, ask, role, bot


@pytest.mark.asyncio
async def test_group_reminder_dispatch_storage_and_due_send(
    reminders: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod, models, factory, ask, role, bot = reminders
    assert not await ask("/定时提醒@AnotherBot 列表")
    assert not await ask("/定时提醒 列表", anonymous=True)
    body = "@Alice [CQ:at,qq=all] **literal**"
    assert "已创建本群提醒 [1]" in await ask(
        f"/定时提醒@YawnBot 创建 晨会 | 一次 2099-01-02 08:00 | {body}"
    )
    async with factory() as db:
        row = await db.get(mod.ScheduledReminder, 1)
        assert row.group_id != GROUP_ID and row.creator_user_id != TELEGRAM_ID
        assert row.message_segments == [
            {"type": "text", "data": {"text": body}, "telegram_bot_id": bot.self_id}
        ]
        group = await db.get(models["BotGroup"], row.group_id)
        assert group.platform == "telegram" and group.platform_id == str(GROUP_ID)
    assert "晨会" in await ask("/提醒 列表")
    assert body in await ask("/提醒 查看 1")
    assert "已停用" in await ask("/定时提醒 停用 1")
    assert await mod._deliver_reminder(1, force=False) == "disabled"
    assert "已启用" in await ask("/定时提醒 启用 1")
    # Avoid echoing genuine user messages or invoking an online API.
    send = AsyncMock(wraps=bot.adapter.request)
    monkeypatch.setattr(bot.adapter, "request", send)
    monkeypatch.setattr(
        mod, "get_bot", Mock(side_effect=AssertionError("no QQ fallback"))
    )
    # Execute the exact callback and ID registered by the user-facing command,
    # not an independent direct call to the sender.
    scheduled = mod.scheduler.add_job.call_args
    callback = scheduled.args[0]
    assert scheduled.kwargs["id"] == mod._job_id(1)
    assert scheduled.kwargs["args"] == [1]
    await callback(*scheduled.kwargs["args"])
    request = send.await_args.args[0]
    assert request.url.path.endswith("/sendMessage")
    assert request.json["chat_id"] == str(GROUP_ID)
    assert request.json["text"] == body
    assert "parse_mode" not in request.json
    async with factory() as db:
        row = await db.get(mod.ScheduledReminder, 1)
        assert not row.enabled and row.last_success_at and row.last_error is None
    role["status"] = "member"
    assert "只有已验证" in await ask("/提醒 确认删除 1")
    role["status"] = "unavailable"
    assert "只有已验证" in await ask("/提醒 列表")
    role["status"] = "creator"
    assert "已删除" in await ask("/提醒 确认删除 1")
    assert "没有本群提醒" in await ask("/提醒 列表")


@pytest.mark.asyncio
@pytest.mark.parametrize("can_pin", [True, False])
async def test_group_all_reminder_pins_exact_sent_message_or_warns(
    reminders: Any, monkeypatch: pytest.MonkeyPatch, *, can_pin: bool
) -> None:
    mod, _models, factory, ask, _role, bot = reminders
    assert "填写提醒内容" in await ask("/提醒 创建 晨会 | 每天 08:00 | @全体成员")
    assert "已创建本群提醒 [1]" in await ask(
        "/提醒 创建 晨会 | 一次 2099-01-02 08:00 | @全体成员 晨会开始 @Alice"
    )
    assert "@全体成员 晨会开始 @Alice" in await ask("/提醒 查看 1")

    original_request = bot.adapter.request

    async def request(setup: Any) -> Any:
        if setup.url.path.endswith("/pinChatMessage"):
            if not can_pin:
                raise ActionFailed
            return Response(200, content='{"result":true}')
        return await original_request(setup)

    send = AsyncMock(side_effect=request)
    monkeypatch.setattr(bot.adapter, "request", send)
    monkeypatch.setattr(
        mod, "get_bot", Mock(side_effect=AssertionError("no QQ fallback"))
    )
    scheduled = mod.scheduler.add_job.call_args
    await scheduled.args[0](*scheduled.kwargs["args"])
    requests = [call.args[0] for call in send.await_args_list]
    assert [req.url.path.rsplit("/", 1)[-1] for req in requests] == (
        ["sendMessage", "pinChatMessage"]
        if can_pin
        else ["sendMessage", "pinChatMessage", "sendMessage"]
    )
    assert all(req.json["chat_id"] == str(GROUP_ID) for req in requests)
    assert requests[0].json["text"] == "晨会开始 @Alice"
    expected_message_id = "11"
    assert requests[1].json["message_id"] == expected_message_id
    if not can_pin:
        assert "未能置顶" in requests[2].json["text"]
    async with factory() as db:
        row = await db.get(mod.ScheduledReminder, 1)
        assert not row.enabled and row.last_success_at and row.last_error is None


@pytest.mark.asyncio
@pytest.mark.parametrize("still_member", [True, False])
async def test_group_reminder_restores_native_member_mention(
    reminders: Any, monkeypatch: pytest.MonkeyPatch, *, still_member: bool
) -> None:
    mod, _models, _factory, ask, _role, bot = reminders
    label = "无用户名同学"
    # Have Telegram interpret the name as a typed member, not just plain text.
    prefix = "/提醒 创建 班会 | 一次 2099-01-02 08:00 | 📅 "
    target = {"id": 321, "is_bot": False, "first_name": label}
    await ask(
        prefix + label + " 请到场",
        entities=[
            {
                "type": "text_mention",
                "offset": len(prefix.encode("utf-16-le")) // 2,
                "length": len(label),
                "user": target,
            }
        ],
    )
    original_request = bot.adapter.request

    async def request(setup: Any) -> Any:
        if setup.url.path.endswith("/getChatMember"):
            status = "member" if still_member else "left"
            return Response(
                200,
                content=json.dumps(
                    {
                        "result": {
                            "user": target,
                            "status": status,
                        }
                    }
                ),
            )
        return await original_request(setup)

    send = AsyncMock(side_effect=request)
    monkeypatch.setattr(bot.adapter, "request", send)
    scheduled = mod.scheduler.add_job.call_args
    assert scheduled is not None
    await scheduled.args[0](*scheduled.kwargs["args"])
    get_member, sent = (call.args[0] for call in send.await_args_list)
    assert get_member.json["user_id"] == str(target["id"])
    assert all(req.json["chat_id"] == str(GROUP_ID) for req in (get_member, sent))
    assert sent.json["text"] == f"📅 {label} 请到场"
    assert "parse_mode" not in sent.json
    if still_member:
        (entity,) = json.loads(sent.json["entities"])
        assert entity["type"] == "text_mention" and entity["user"]["id"] == target["id"]
        assert entity["offset"] == len("📅 ".encode("utf-16-le")) // 2
        assert entity["length"] == len(label)
    else:
        assert "entities" not in sent.json


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "api", "extra"),
    [
        ("photo", "sendPhoto", {"width": 500, "height": 600}),
        ("voice", "sendVoice", {"duration": 3}),
        ("document", "sendDocument", {"file_name": "agenda.txt"}),
    ],
)
async def test_group_reminder_sends_native_quoted_attachment(
    reminders: Any, monkeypatch: pytest.MonkeyPatch, kind: str, api: str, extra: dict
) -> None:
    mod, _models, _factory, ask, role, bot = reminders
    body = "/提醒 创建 班会 | 一次 2099-01-02 08:00 | 开会啦"
    reply = _group_update("media")["message"]
    reply.pop("text")
    media = {"file_id": "synthetic_media", "file_unique_id": "unique", **extra}

    def add_media(size: int) -> None:
        sized = {**media, "file_size": size}
        reply[kind] = [sized] if kind == "photo" else sized

    add_media(51 * 1024 * 1024)
    assert "附件超过" in await ask(body, reply=reply)
    add_media(512)
    reply["has_protected_content"] = True
    assert "可转发" in await ask(body, reply=reply)
    reply.pop("has_protected_content")
    role["status"] = "member"
    assert "只有已验证" in await ask(body, reply=reply)
    role["status"] = "administrator"
    assert "已创建本群提醒 [1]" in await ask(body, reply=reply)
    assert "[含附件]" in await ask("/提醒 查看 1")

    original_request = bot.adapter.request

    async def request(setup: Any) -> Any:
        if setup.url.path.endswith(f"/{api}"):
            return Response(
                200, content=json.dumps({"result": _group_update("sent")["message"]})
            )
        return await original_request(setup)

    send = AsyncMock(side_effect=request)
    monkeypatch.setattr(bot.adapter, "request", send)
    scheduled = mod.scheduler.add_job.call_args
    await scheduled.args[0](*scheduled.kwargs["args"])
    text_request, media_request = (call.args[0] for call in send.await_args_list)
    assert text_request.url.path.endswith("/sendMessage")
    assert text_request.json["text"] == "开会啦"
    assert media_request.url.path.endswith(f"/{api}")
    assert media_request.json["chat_id"] == str(GROUP_ID)
    assert media_request.json[kind] == "synthetic_media"


@pytest.mark.asyncio
async def test_group_quota_qq_isolation_feature_gate_and_offline_bot(
    reminders: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod, models, factory, ask, _role, _bot_obj = reminders
    create = "/提醒 创建 早读 | 每天 07:00 | 阅读"
    assert "已创建" in await ask(create)
    async with factory() as db:
        tg = await db.get(mod.ScheduledReminder, 1)
        gid, uid = tg.group_id, tg.creator_user_id
        db.add(models["BotGroup"](group_id=1234, group_name="QQ 群"))
        db.add(
            models["BotGroup"](
                group_id=-900,
                platform="telegram",
                platform_id="-777",
                group_name="其他群",
            )
        )
        await db.flush()

        def row(group_id: int, title: str) -> Any:
            return mod.ScheduledReminder(
                group_id=group_id,
                creator_user_id=uid,
                name=title,
                target_type="group",
                cron_expression="0 1 * * *",
                message_segments=[],
                enabled=False,
            )

        foreign = row(-900, "其他群秘密")
        qq = row(1234, "QQ 秘密")
        db.add_all([foreign, qq, *[row(gid, "配额") for _ in range(69)]])
        await db.commit()
        assert [r.group_id for r in await mod._list_known_groups(db)] == [1234]
        with pytest.raises(ValueError, match="QQ 群"):
            await mod._ensure_group(None, db, gid)
        foreign_id, qq_id = foreign.id, qq.id
    result = await ask("/提醒 列表")
    assert "秘密" not in result and "下一页" in result
    for rid in (foreign_id, qq_id):
        assert "本群没有" in await ask(f"/提醒 确认删除 {rid}")
    assert "70" in await ask(create)
    async with factory() as db:
        db.add(models["GroupFeature"](group_id=gid, feature="reminder", enabled=False))
        await db.commit()
    assert "未开启" in await ask("/提醒 列表")
    assert await mod._deliver_reminder(1, force=False) == "feature_disabled"
    async with factory() as db:
        feature = await db.get(models["GroupFeature"], (gid, "reminder"))
        feature.enabled = True
        await db.commit()
    qq_bot = Mock(side_effect=AssertionError("no QQ fallback"))
    monkeypatch.setattr(mod, "get_bots", dict)
    monkeypatch.setattr(mod, "get_bot", qq_bot)
    assert await mod._deliver_reminder(1, force=False) == "error"
    qq_bot.assert_not_called()
    async with factory() as db:
        saved = await db.get(mod.ScheduledReminder, 1)
        assert "原 Bot" in saved.last_error and saved.last_success_at is None
        assert await db.get(mod.ScheduledReminder, qq_id) is not None
        assert await db.get(mod.ScheduledReminder, foreign_id) is not None


@pytest.mark.asyncio
async def test_legacy_qq_outbound_preserves_rich_segments_and_unknown_fails_closed(
    reminders: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod, models, factory, _ask, _role, _bot_obj = reminders
    qq_group_id = 1234
    async with factory() as db:
        db.add(models["BotGroup"](group_id=qq_group_id, group_name="QQ 群"))
        await db.flush()
        row = mod.ScheduledReminder(
            group_id=qq_group_id,
            creator_user_id=123,
            name="QQ 提醒",
            target_type="group",
            cron_expression="0 1 * * *",
            enabled=True,
            message_segments=[
                {"type": "at", "data": {"qq": "123"}},
                {"type": "text", "data": {"text": "签到"}},
            ],
        )
        db.add(row)
        await db.commit()
        rid = row.id
    qq = Mock()
    qq.send_group_msg = AsyncMock()
    monkeypatch.setattr(mod, "get_bot", lambda: qq)
    registry = Mock(side_effect=AssertionError("QQ must not use TG registry"))
    monkeypatch.setattr(mod, "get_bots", registry)
    assert await mod._deliver_reminder(rid, force=False) == "success"
    delivered = qq.send_group_msg.await_args.kwargs
    assert delivered["group_id"] == qq_group_id
    assert (
        delivered["message"][0].type == "at"
        and delivered["message"][0].data["qq"] == "123"
    )
    assert delivered["message"][1].data["text"] == "签到"
    async with factory() as db:
        group = await db.get(models["BotGroup"], qq_group_id)
        group.platform = "unknown-secret-source-value"
        await db.commit()
    assert await mod._deliver_reminder(rid, force=False) == "error"
    qq.send_group_msg.assert_awaited_once()
    registry.assert_not_called()
    async with factory() as db:
        assert (
            "unknown-secret-source-value"
            not in (await db.get(mod.ScheduledReminder, rid)).last_error
        )
