"""Original Agent dispatch and scoped human-confirmed Telegram announcements."""

from __future__ import annotations

import json
import time
from copy import deepcopy
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event, GroupMessageEvent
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

CREATE = "create_group_announcement"
DELETE = "delete_group_notice"
READ = "list_group_notices"
_TARGET = 301


@pytest_asyncio.fixture
async def harness(  # noqa: C901, PLR0915 - full offline registered path
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Any:
    import nonebot_plugin_orm as orm

    from src.plugins.yawn_core import telegram_group
    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        manage as telegram_group_manage,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.capabilities import (
        enabled_group_bindings,
    )
    from src.plugins.yawn_core.yawn_agent.group import group_manage
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeGroupReader,
        ToolExecutionContext,
    )
    from src.plugins.yawn_core.yawn_agent.tools.executor import execute_tool_with_meta
    from src.yawn_telegram_adapter import Adapter

    _, db, models, _ = capture_db
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    scoped = async_scoped_session(factory, scopefunc=lambda: "notices")
    monkeypatch.setattr(orm, "_scoped_sessions", scoped, raising=False)
    monkeypatch.setattr(orm, "get_session", factory)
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
    adapter, bot = _bot()
    assert isinstance(bot.adapter, Adapter)
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _: ("disabled", "admin")
    )
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "1")
    monkeypatch.setattr(group_manage, "data_dir", lambda: tmp_path)
    telegram_group_manage._model_pending.clear()
    group_manage.reset_for_tests()
    config = await db.get(models["GroupAgentConfig"], -8)
    config.tool_allowlist = [CREATE, DELETE]
    await db.commit()
    state = SimpleNamespace(
        seq=30,
        now=0.0,
        receipt="",
        pin=True,
        delete=True,
        actor="creator",
        bot_pin=True,
        bot_restrict=True,
        member_role="member",
        text="小助手，管理本群公告",
        quote=None,
        permissions={"can_send_messages": True, "can_send_documents": True,
                     "can_invite_users": True, "can_manage_topics": True},
    )
    sent: list[dict[str, Any]] = []
    actions: list[tuple[str, int]] = []

    async def advance(seconds: float) -> None:
        state.now += seconds

    bot.adapter._outbound_pacers[bot.self_id] = TelegramOutboundPacer(
        clock=lambda: state.now, sleep=advance
    )

    async def http(req: Request) -> Response:  # noqa: C901 - mock native API
        api = req.url.path.rsplit("/", 1)[-1]
        args = req.json or {}
        assert int(args["chat_id"]) == GROUP_ID
        if api == "getChatMember":
            uid = int(args["user_id"])
            result: Any = _get_member_payload(
                state.actor if uid == TELEGRAM_ID else "administrator", uid
            )
            if uid == int(bot.self_id):
                result["user"]["is_bot"] = True
                result["can_pin_messages"] = state.bot_pin
                result["can_restrict_members"] = state.bot_restrict
            elif uid == _TARGET:
                result = _get_member_payload(state.member_role, uid)
        elif api == "getChat":
            result = {
                "id": GROUP_ID, "type": "supergroup", "title": "当前群",
                "accent_color_id": 0, "max_reaction_count": 1,
                "permissions": state.permissions,
            }
        elif api == "setChatPermissions":
            assert args["use_independent_chat_permissions"] in ("true", True)
            perms = args["permissions"]
            state.permissions = json.loads(perms) if isinstance(perms, str) else perms
            actions.append((api, GROUP_ID))
            result = True
        elif api == "sendMessage":
            state.seq += 1
            result = _group_update(args["text"])["message"]
            result.update(message_id=state.seq)
            result["from"].update(id=int(bot.self_id), is_bot=True)
            if state.receipt == "other-bot":
                result["from"]["id"] += 1
            elif state.receipt == "text":
                result["text"] = "not the submitted text"
            elif state.receipt == "chat":
                result["chat"]["id"] -= 1
            elif state.receipt == "stale":
                result["message_id"] = 1
            sent.append(result)
        else:
            assert api in {"pinChatMessage", "deleteMessage"}
            actions.append((api, int(args["message_id"])))
            result = state.pin if api == "pinChatMessage" else state.delete
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    monkeypatch.setattr(adapter, "request", request_adapter(http))

    async def tool(name: str, args: dict[str, Any] | None = None) -> Any:
        raw = _group_update(state.text)
        if state.quote:
            raw["message"]["reply_to_message"] = deepcopy(state.quote)
        event = Event.parse_event(raw)
        assert isinstance(event, GroupMessageEvent)
        incoming = incoming_from_telegram(event)
        assert incoming
        allowed = AsyncMock(return_value=True)
        bindings = await enabled_group_bindings(
            bot=bot,
            event=event,
            incoming=incoming,
            request_text=incoming.text,
            group_id=-8,
            user_id=-5,
            bot_id=-4,
            allowed=allowed,
            session_factory=factory,
        )
        unavailable = AsyncMock(
            side_effect=AssertionError("unexpected non-native action")
        )
        reader = NativeGroupReader(
            allowed,
            unavailable,
            unavailable,
            bindings=bindings,
            basic_reads=False,
            actor_scope=(-8, -5),
        )
        ctx = ToolExecutionContext(
            bot,
            -8,
            -5,
            db,
            BotGroupCapabilities(role="admin", can_manage=True, actions=reader.actions),
            native_group_reader=reader,
            actor_can_manage=True,
            current_intent_text=incoming.text,
        )
        return (await execute_tool_with_meta(name, args or {}, context=ctx)).payload

    async def confirm(quote: dict[str, Any], *, human: int = TELEGRAM_ID) -> str:
        state.seq += 1
        raw = _group_update("/确认群管")
        raw["message"].update(message_id=state.seq, reply_to_message=deepcopy(quote))
        raw["message"]["from"]["id"] = human
        before = len(sent)
        await bot.handle_event(Event.parse_event(raw))
        await scoped.remove()
        return "\n".join(message["text"] for message in sent[before:])

    return SimpleNamespace(**locals())


@pytest.mark.asyncio
async def test_original_schemas_publish_pin_list_and_withdraw_after_owner_quote(
    harness: Any,
) -> None:
    h = harness
    body = "读书会周六改到下午三点。" * 9 + "请携带借书证；地点是新馆。"
    args = {"content": body, "pinned": True}
    assert (await h.tool(READ))["result"]["notices"] == []
    assert (await h.tool(CREATE, {"content": body, "confirm_required": True}))[
        "error_code"
    ] == "permission"
    from src.plugins.yawn_core.yawn_agent.tools.result_speech import (
        build_speech_evidence,
    )

    preview = await h.tool(CREATE, args)
    assert preview["result"]["executed"] is False
    evidence = build_speech_evidence(CREATE, preview)
    assert not evidence.ok and evidence.delivery_state == "pending_confirmation"
    actual = build_speech_evidence(CREATE, {"ok": True, "result": {"published": True}})
    assert actual.ok and actual.summary == "群公告已发布"

    quote = h.sent[-1]
    assert body in quote["text"] and not h.actions
    await h.confirm(quote, human=301)
    await h.confirm({**quote, "message_id": 1})
    await h.confirm({**quote, "forward_date": 1})
    assert len(h.sent) == 1 and not h.actions
    assert "已置顶" in await h.confirm(quote)
    await h.confirm(quote)
    delivered = next(row for row in h.sent if row["text"] == body)
    assert h.actions == [("pinChatMessage", delivered["message_id"])]
    results = (await h.tool(READ, {"keyword": "借书证", "limit": 1}))["result"]
    (record,) = results["notices"]
    assert record["content"] == body and "本 Bot" in results["scope"]
    assert (await h.tool(READ, {"keyword": "不存在"}))["result"]["notices"] == []
    assert "相同" in (await h.tool(CREATE, args))["result"]["detail"]
    assert not (await h.tool(DELETE, {"notice_id": str(quote["message_id"])}))[
        "result"
    ]["proposed"]
    assert (await h.tool(DELETE, {"notice_id": record["notice_id"]}))["result"][
        "requires_user_confirmation"
    ]
    assert len(h.actions) == 1
    assert "已完成" in await h.confirm(h.sent[-1])
    assert h.actions[-1] == ("deleteMessage", delivered["message_id"])
    assert (await h.tool(READ))["result"]["notices"] == []
    assert [e["action"] for e in h.group_manage.audit_rows(-8, result="success")] == [
        "delete_notice",
        "announce",
    ]
    assert not h.group_manage.audit_rows(GROUP_ID)


@pytest.mark.asyncio
async def test_receipts_revocation_and_partial_success_are_not_marked_pinned(
    harness: Any,
) -> None:
    h = harness
    body = "图书馆下午闭馆。"
    for kind in ("other-bot", "chat", "text", "stale"):
        h.state.receipt = kind
        row = await h.tool(CREATE, {"content": body})
        assert row["result"]["proposed"] is False
    h.state.receipt = ""
    assert (await h.tool(CREATE, {"content": body}))["result"]["proposed"]
    h.state.receipt = "other-bot"
    assert "有效回执" in await h.confirm(h.sent[-1])
    h.state.receipt = ""
    assert not (await h.tool(READ))["result"]["notices"]
    assert (await h.tool(CREATE, {"content": body}))["result"]["proposed"]
    quote = h.sent[-1]
    h.config.tool_allowlist = [DELETE]
    await h.db.commit()
    assert "白名单" in await h.confirm(quote)
    h.config.tool_allowlist = [CREATE, DELETE]
    await h.db.commit()
    h.state.pin = False
    assert (await h.tool(CREATE, {"content": body, "pinned": True}))["result"][
        "proposed"
    ]
    assert "未确认置顶" in await h.confirm(h.sent[-1])
    (row,) = (await h.tool(READ))["result"]["notices"]
    assert row["content"] == body
    h.state.delete = False
    await h.tool(DELETE, {"notice_id": row["notice_id"]})
    assert "未确认" in await h.confirm(h.sent[-1])
    assert (await h.tool(READ))["result"]["notices"] == [row]
    h.state.actor = "member"
    assert (await h.tool(DELETE, {"notice_id": row["notice_id"]}))[
        "error_code"
    ] == "permission"


@pytest.mark.asyncio
async def test_whole_mute_preserves_defaults_and_refuses_overwriting_admin_changes(
    harness: Any,
) -> None:
    h = harness
    tool = "set_whole_group_mute"
    h.config.tool_allowlist = [tool]
    await h.db.commit()
    h.state.text = "关闭全员禁言"
    assert not (await h.tool(tool, {"enable": False}))["result"]["proposed"]
    h.state.text = "小助手，开启全员禁言"
    assert not (await h.tool(tool, {"enable": False}))["ok"]
    assert (await h.tool(tool, {"enable": True}))["result"]["proposed"]
    preview = h.sent[-1]
    await h.confirm(preview, human=301)
    assert not h.actions
    h.state.bot_restrict = False
    await h.confirm(preview)
    assert not h.actions
    h.state.bot_restrict = True
    assert (await h.tool(tool, {"enable": True}))["result"]["proposed"]
    h.state.permissions["can_send_photos"] = True
    assert "已变化" in await h.confirm(h.sent[-1])
    assert not h.actions


@pytest.mark.asyncio
async def test_whole_mute_restores_only_unchanged_bot_mute(harness: Any) -> None:
    h = harness
    tool = "set_whole_group_mute"
    h.config.tool_allowlist = [tool]
    await h.db.commit()
    original = dict(h.state.permissions)
    h.state.text = "开启全员禁言"
    assert (await h.tool(tool, {"enable": True}))["result"]["proposed"]
    assert "已完成" in await h.confirm(h.sent[-1])
    assert {k for k, v in h.state.permissions.items() if v} == {
        "can_invite_users", "can_manage_topics",
    }
    h.state.text = "解除全员禁言"
    assert (await h.tool(tool, {"enable": False}))["result"]["proposed"]
    h.state.permissions["can_change_info"] = True
    assert "已变化" in await h.confirm(h.sent[-1])
    assert len(h.actions) == 1
    h.state.permissions["can_change_info"] = False
    assert (await h.tool(tool, {"enable": False}))["result"]["proposed"]
    assert "已完成" in await h.confirm(h.sent[-1])
    assert {k for k, v in h.state.permissions.items() if v} == set(original)
    assert h.actions == [("setChatPermissions", GROUP_ID)] * 2
    assert "telegram_whole_mute" not in h.group_manage.load(-8)
    assert len(h.group_manage.audit_rows(-8, result="success")) == len(h.actions)


@pytest.mark.asyncio
async def test_recall_only_real_quoted_author_after_confirmation(harness: Any) -> None:
    h = harness
    tool = "recall_message"
    h.config.tool_allowlist = [tool]
    await h.db.commit()
    h.state.text = "@YawnBot 撤回这条消息"
    assert not (await h.tool(tool, {"message_id": 8}))["ok"]
    quote = _group_update("原消息")["message"]
    quote.update(date=int(time.time()), message_id=8)
    quote["from"]["id"] = 301
    h.state.quote = {**quote, "forward_date": 1}
    assert not (await h.tool(tool, {"message_id": 8}))["ok"]
    h.state.quote = quote
    assert not (await h.tool(tool, {"message_id": 9}))["ok"]
    assert (await h.tool(tool, {"message_id": 8}))["result"]["proposed"]
    assert not h.actions and "301" in h.sent[-1]["text"]
    h.state.member_role = "administrator"
    await h.confirm(h.sent[-1])
    assert not h.actions
    h.state.member_role = "member"
    assert (await h.tool(tool, {"message_id": 8}))["result"]["proposed"]
    exact = h.sent[-1]
    await h.confirm({**exact, "message_id": 1})
    assert not h.actions
    assert "已完成" in await h.confirm(exact)
    await h.confirm(exact)
    assert h.actions == [("deleteMessage", 8)]
