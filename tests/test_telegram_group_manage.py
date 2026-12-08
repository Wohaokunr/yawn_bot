"""Simulated Bot API against real registered group rename and QQ policy/storage."""

from __future__ import annotations

import json
import time
from copy import deepcopy
from typing import TYPE_CHECKING, Any

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from sqlalchemy.ext.asyncio import async_scoped_session, async_sessionmaker
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import (
    GROUP_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_transport import TELEGRAM_ID, core, request_adapter

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
async def test_registered_current_group_moderation(  # noqa: C901, PLR0915
    capture_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import nonebot_plugin_orm as orm

    from src.plugins.yawn_core import telegram_group
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer
    from src.plugins.yawn_core.yawn_agent import group_manage as manage
    from src.yawn_telegram_adapter import Adapter

    _, db, models, _ = capture_db
    cls, bot = _bot()
    assert isinstance(bot.adapter, Adapter)
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    sessions = async_scoped_session(factory, scopefunc=lambda: "telegram-admin")
    # The dialogue matcher and authorization retry use fresh sessions; keep them
    # on this synthetic database too, even if ORM was not previously initialized.
    monkeypatch.setattr(orm, "_session_factory", factory, raising=False)
    monkeypatch.setattr(orm, "_scoped_sessions", sessions, raising=False)
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(
        nb_message,
        "_run_preprocessors",
        {
            dep
            for dep in nb_message._run_preprocessors
            if dep.call is telegram_group.require_explicit_telegram_group_route
        },
    )
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _: ("disabled", "admin")
    )
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setattr(manage, "data_dir", lambda: tmp_path)
    manage.reset_for_tests()
    now = 0.0

    async def advance(seconds: float) -> None:
        nonlocal now
        now += seconds

    bot.adapter._outbound_pacers[bot.self_id] = TelegramOutboundPacer(
        clock=lambda: now, sleep=advance
    )
    actor_role = "creator"
    bot_right = True
    received = True
    target = 301
    target_role = "member"
    restrict_right = True
    mutes: list[dict[str, Any]] = []
    extra_writes: list[tuple[str, dict[str, Any]]] = []
    roles: list[int] = []
    writes: list[tuple[int, str]] = []
    sent: list[str] = []

    async def request(setup: Request) -> Response:
        nonlocal seq
        data = setup.json
        assert data is not None and int(data["chat_id"]) == GROUP_ID
        method = setup.url.path.rsplit("/", 1)[-1]
        if method == "getChatMember":
            uid = int(data["user_id"])
            roles.append(uid)
            result: Any = _get_member_payload(
                {TELEGRAM_ID: actor_role, target: target_role}.get(
                    uid, "administrator"
                ),
                uid,
            )
            if uid == int(bot.self_id):
                result["can_change_info"] = bot_right
                result["can_restrict_members"] = restrict_right
                result["user"]["is_bot"] = True
        elif method == "getChat":
            result = {
                "id": GROUP_ID,
                "type": "supergroup",
                "title": "当前群",
                "accent_color_id": 0,
                "max_reaction_count": 1,
                "permissions": {"can_send_messages": True, "can_invite_users": True},
            }
        elif method == "restrictChatMember":
            mutes.append(data)
            result = True
        elif method in {
            "deleteMessage",
            "setChatAdministratorCustomTitle",
            "unbanChatMember",
        }:
            extra_writes.append((method, dict(data)))
            result = True
        elif method == "setChatTitle":
            writes.append((int(data["chat_id"]), data["title"]))
            result = received
        else:
            assert method == "sendMessage"
            sent.append(data["text"])
            seq += 1
            result = _group_update("receipt")["message"]
            result["message_id"] = seq
            result["from"].update(id=int(bot.self_id), is_bot=True)
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    monkeypatch.setattr(cls, "request", request_adapter(request))
    seq = 10

    async def say(
        text: str, *, sender: int = TELEGRAM_ID, chat: int = GROUP_ID, **fields: Any
    ) -> str:
        nonlocal seq
        seq += 1
        update = _group_update(text)
        update["message"].update(message_id=seq, **deepcopy(fields))
        update["message"]["from"]["id"] = sender
        update["message"]["chat"]["id"] = chat
        sent.clear()
        await bot.handle_event(Event.parse_event(update))
        await sessions.remove()
        return "\n".join(sent)

    proposal = "/群改名@YawnBot  新 的群名"
    confirm = "确认改名为 新 的群名"
    monkeypatch.delenv("TELEGRAM_GROUP_MANAGE", raising=False)
    assert await say(proposal) == ""
    assert roles == [] and writes == []
    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "1")
    assert "另发" in await say(proposal)
    assert writes == []
    await say(confirm, sender=301)
    await say(confirm, chat=GROUP_ID - 1)
    assert writes == []
    assert "已改名" in await say(confirm)
    await say(confirm)
    assert writes == [(GROUP_ID, "新 的群名")]
    assert roles == [TELEGRAM_ID, int(bot.self_id)] * 2
    audit = manage.audit_rows(-8)
    assert [(e["actor_id"], e["source"], e["result"]) for e in audit] == [
        ("-5", "telegram_group", "success")
    ]
    assert manage.audit_rows(GROUP_ID) == []
    assert manage.used_today(-5) == 1

    assert "另发" in await say(proposal)
    assert "取消" in await say("取消")
    await say(confirm)
    assert "另发" in await say(proposal)
    await say(confirm, forward_date=1)
    assert len(writes) == 1
    assert "另发" in await say(proposal)
    actor_role = "member"
    assert "不是" in await say(confirm)
    assert manage.audit_rows(-8)[0]["result"] == "denied"
    actor_role = "administrator"
    assert "只允许群主" in await say(proposal)
    manage.set_policy(-8, {"admin_actions": ["rename"]}, actor="fixture")
    assert "另发" in await say(proposal)
    bot_right = False
    assert "缺少" in await say(confirm)
    bot_right = True
    assert "另发" in await say(proposal)
    monkeypatch.delenv("TELEGRAM_GROUP_AGENT_DIALOGUE")
    assert "未对你开放" in await say(confirm)
    assert len(writes) == 1
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    assert "另发" in await say(proposal)
    received = False
    assert "未确认" in await say(confirm)
    assert writes == [(GROUP_ID, "新 的群名")] * 2
    assert manage.audit_rows(-8)[0]["result"] == "failed"
    assert manage.used_today(-5) == 1
    # Native reply proves the target, never a numeric command argument.
    mute = "/群禁言 5"
    confirmation = "确认禁言 301 5分钟"
    quoted = _group_update("普通成员自己的发言")["message"]
    quoted["from"]["id"] = target
    actor_role = "creator"
    assert "回复" in await say(mute)
    assert "回复" in await say(
        mute,
        reply_to_message={**quoted, "chat": {"type": "supergroup", "id": GROUP_ID - 2}},
    )
    actor_role = "administrator"
    assert "只允许群主" in await say(mute, reply_to_message=quoted)
    manage.set_policy(
        -8,
        {"admin_actions": ["mute", "rename"], "max_mute_minutes": 10},
        actor="fixture",
    )
    assert "最多" in await say("/群禁言 15", reply_to_message=quoted)
    assert "另发" in await say(mute, reply_to_message=quoted)
    assert not mutes
    await say(confirmation, sender=301)
    assert not mutes
    target_role = "administrator"
    assert "普通成员" in await say(confirmation)
    assert not mutes
    target_role = "member"
    assert "另发" in await say(mute, reply_to_message=quoted)
    restrict_right = False
    assert "缺少" in await say(confirmation)
    assert not mutes
    restrict_right = True
    assert "另发" in await say(mute, reply_to_message=quoted)
    monkeypatch.delenv("TELEGRAM_GROUP_MANAGE")
    assert "未修改" in await say(confirmation)
    assert not mutes
    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "1")
    assert "另发" in await say(mute, reply_to_message=quoted)
    expected_until = int(time.time()) + 300
    assert "已在本群禁言" in await say(confirmation)
    (effect,) = mutes
    assert int(effect["user_id"]) == target and int(effect["chat_id"]) == GROUP_ID
    assert expected_until <= int(effect["until_date"]) <= int(time.time()) + 300
    granted = effect["permissions"]
    if isinstance(granted, str):
        granted = json.loads(granted)
    assert granted["can_send_messages"] is False
    assert granted["can_invite_users"] is True
    assert not any(
        granted.get(k)
        for k in ("can_pin_messages", "can_change_info", "can_manage_topics")
    )
    row = manage.audit_rows(-8)[0]
    assert (row["action"], row["result"], row["actor_id"], row["target_id"]) == (
        "mute",
        "success",
        "-5",
        "-3",
    )
    assert manage.audit_rows(GROUP_ID) == []
    await say(confirmation)
    assert len(mutes) == 1
    actor_role = "creator"
    manage.reset_for_tests()
    assert "另发" in await say("/群移出", reply_to_message=quoted)
    target_role = "administrator"
    assert "普通成员" in await say("确认移出 301")
    assert not extra_writes
    assert "另发" in await say("/群头衔 主持", reply_to_message=quoted)
    assert "已完成" in await say("确认头衔 301 主持")
    assert extra_writes[-1] == (
        "setChatAdministratorCustomTitle",
        {
            "chat_id": str(GROUP_ID),
            "user_id": str(target),
            "custom_title": "主持",
        },
    )
    target_role = "member"
    assert "只能给" in await say("/群头衔 主持", reply_to_message=quoted)
    assert "另发" in await say("/群移出", reply_to_message=quoted)
    assert "已完成" in await say("确认移出 301")
    assert extra_writes[-1] == (
        "unbanChatMember",
        {
            "chat_id": str(GROUP_ID),
            "user_id": str(target),
            "only_if_banned": "false",
        },
    )
    assert "引用" in await say("/群撤回", reply_to_message=quoted)
    bot_quote = deepcopy(quoted)
    bot_quote["message_id"] = 8
    bot_quote["from"].update(id=int(bot.self_id), is_bot=True)
    assert "另发" in await say("/群撤回", reply_to_message=bot_quote)
    assert "已完成" in await say("确认撤回 8")
    assert extra_writes[-1] == (
        "deleteMessage",
        {"chat_id": str(GROUP_ID), "message_id": "8"},
    )
    # An original Agent tool can only stage a native preview. Quoting it is a new
    # registered human message; a model can't execute or replay the action.
    from nonebot.adapters.telegram.event import GroupMessageEvent

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.telegram_group_admin_bindings import (
        admin_bindings,
    )
    from src.plugins.yawn_core.yawn_agent.tool_execution import (
        NativeGroupReader,
        ToolExecutionContext,
    )
    from src.plugins.yawn_core.yawn_agent.tools import _run_handler_with_policy

    received = True  # Reset the earlier deliberately missing Telegram receipt.

    async def still_allowed() -> bool:
        return True

    async def unavailable(*_: object) -> dict[str, Any]:
        msg = "OneBot lookup is forbidden"
        raise AssertionError(msg)

    raw = _group_update("把群名改为周末书房")
    seq += 1
    raw["message"]["message_id"] = seq
    event = Event.parse_event(raw)
    assert isinstance(event, GroupMessageEvent)
    incoming = incoming_from_telegram(event)
    assert incoming
    monkeypatch.setattr(
        orm, "get_session", async_sessionmaker(db.bind, expire_on_commit=False)
    )
    bindings = await admin_bindings(
        bot=bot,
        event=event,
        incoming=incoming,
        group_id=-8,
        user_id=-5,
        bot_id=-4,
        allowed=still_allowed,
    )
    reader = NativeGroupReader(
        still_allowed, unavailable, unavailable, bindings=bindings, basic_reads=False
    )
    config = await db.get(models["GroupAgentConfig"], -8)
    config.tool_allowlist = ["set_group_name"]
    await db.commit()
    ctx = ToolExecutionContext(
        bot,
        -8,
        -5,
        db,
        BotGroupCapabilities(role="admin", can_manage=True, actions=reader.actions),
        native_group_reader=reader,
        actor_can_manage=True,
        privileged_allowlist=frozenset({"set_group_name"}),
        current_intent_text=incoming.text,
    )
    before = list(writes)
    projected = await _run_handler_with_policy(
        "set_group_name", {"group_name": "周末书房"}, ctx
    )
    assert (
        projected.result["proposed"]
        and not projected.result["executed"]
        and writes == before
    )
    bound = _group_update("预览")["message"]
    bound["message_id"] = seq
    bound["from"].update(id=int(bot.self_id), is_bot=True)
    await say("/确认群管", sender=301, reply_to_message=bound)
    assert writes == before
    assert "已改名" in await say("/确认群管", reply_to_message=bound)
    await say("/确认群管", reply_to_message=bound)
    assert writes == [*before, (GROUP_ID, "周末书房")]
    group_config = await db.get(models["GroupAgentConfig"], -8)
    group_config.enabled = False
    await db.commit()
    assert "未修改" in await say(proposal)
    manage.reset_for_tests()
