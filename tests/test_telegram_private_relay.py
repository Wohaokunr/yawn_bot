"""Registered Telegram relay: mock HTTP, memory and SQLite; no network."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import TYPE_CHECKING, Any

import nonebot
import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.drivers import Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import GROUP_ID, _bot, _get_member_payload
from test_telegram_private_transport import TELEGRAM_ID, _update, core, request_adapter

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["capture_db", "core"]
_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT_GROUP_RELAY"
_SECOND_GROUP = GROUP_ID - 1


@pytest.mark.asyncio
async def test_registered_relay_requires_bound_human_review(  # noqa: C901, PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, core: Any
) -> None:
    from src.plugins.yawn_core.data_models.global_user_feature import GlobalUserFeature
    from src.plugins.yawn_core.data_models.telegram_private_access import (
        TelegramPrivateAccess,
    )
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import relay
    from src.plugins.yawn_core.yawn_agent.group import agent_bridge as bridge
    from src.plugins.yawn_core.yawn_agent.group import group_manage as manage
    from src.plugins.yawn_core.yawn_agent.private import store as private_store
    from src.yawn_telegram_adapter import Adapter

    _, db, models, _ = capture_db
    cls, bot = _bot()
    second = Bot(cls(nonebot.get_driver()), "601", config=BotConfig(token="601:stub"))
    second.username = "AnotherBot"
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    async with db.bind.begin() as connection:
        await connection.run_sync(
            lambda conn: TelegramPrivateAccess.metadata.create_all(
                conn,
                tables=[TelegramPrivateAccess.__table__, GlobalUserFeature.__table__],
            )
        )
    db.add(
        models["BotUser"](user_id=-9, platform="telegram", platform_id=second.self_id)
    )
    await db.commit()
    member = 301
    monkeypatch.setattr(relay, "get_session", factory)
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            x
            for x in nb_message._event_preprocessors
            if x.call is core.telegram_private_only
        },
    )
    monkeypatch.setattr(manage, "data_dir", lambda: tmp_path / "group")
    monkeypatch.setattr(private_store, "data_dir", lambda: tmp_path / "private-qq")
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START", "1")
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT",
        f"600:{TELEGRAM_ID}:-5,600:{member}:-3,601:{TELEGRAM_ID}:-5",
    )
    monkeypatch.delenv(_FLAG, raising=False)
    bridge.reset_for_tests()
    clock = 0.0

    async def advance(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    for fake in (bot, second):
        assert isinstance(fake.adapter, Adapter)
        monkeypatch.setattr(fake.adapter, "_capture_target", (fake.self_id, GROUP_ID))
        monkeypatch.setattr(fake.adapter, "_startup_check_groups", (GROUP_ID,))
        monkeypatch.setattr(
            fake.adapter, "startup_self_check", lambda _: ("disabled", "admin")
        )
        fake.adapter._outbound_pacers[fake.self_id] = TelegramOutboundPacer(
            clock=lambda: clock, sleep=advance
        )

    seq = 100
    updates: list[tuple[int, dict[str, Any]]] = []
    group_posts: list[dict[str, Any]] = []
    documents: list[tuple[int, str]] = []
    names: list[tuple[int, str]] = []
    deleted: list[tuple[int, int]] = []
    roles = {
        TELEGRAM_ID: "creator",
        member: "administrator",
        600: "administrator",
        601: "administrator",
    }

    async def request(setup: Request) -> Response:
        nonlocal seq
        data = setup.json or setup.data
        assert data is not None
        chat = int(data["chat_id"])
        transport_bot = int(setup.url.path.split("/bot", 1)[1].split(":", 1)[0])
        method = setup.url.path.rsplit("/", 1)[-1]
        if method == "getChatMember":
            assert chat in {GROUP_ID, _SECOND_GROUP}
            uid = int(data["user_id"])
            result: Any = _get_member_payload(roles[uid], uid)
            result["user"]["is_bot"] = uid in {600, 601}
        elif method == "getChat":
            assert chat in {GROUP_ID, _SECOND_GROUP}
            result = {
                "id": chat,
                "type": "supergroup",
                "title": "第二个合成群" if chat == _SECOND_GROUP else "合成群",
                "accent_color_id": 0,
                "max_reaction_count": 1,
            }
        elif method == "deleteMessage":
            deleted.append((chat, int(data["message_id"])))
            result = True
        elif method == "setChatTitle":
            names.append((chat, data["title"]))
            result = True
        elif method == "sendDocument":
            assert chat == GROUP_ID
            documents.append((chat, data["document"]))
            seq += 1
            result = _update("file", chat_type="supergroup")["message"]
            result["message_id"] = seq
            result["chat"]["id"] = chat
        else:
            assert method == "sendMessage" and "parse_mode" not in data
            assert chat in {GROUP_ID, _SECOND_GROUP, TELEGRAM_ID, member}
            seq += 1
            result = _update(
                data["text"], chat_type="supergroup" if chat < 0 else "private"
            )["message"]
            result["message_id"] = seq
            result["chat"]["id"] = chat
            result["from"] = {
                "id": transport_bot,
                "is_bot": True,
                "first_name": "TestBot",
            }
            updates.append((chat, result))
            if chat < 0:
                group_posts.append(result)
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    monkeypatch.setattr(cls, "request", request_adapter(request))

    async def say(
        text: str,
        *,
        quote: dict[str, Any] | None = None,
        actor: int = TELEGRAM_ID,
        peer: Bot = bot,
        group: bool = False,
    ) -> dict[str, Any] | None:
        nonlocal seq
        seq += 1
        raw = _update(text, chat_type="supergroup" if group else "private")
        raw["message"]["message_id"] = seq
        room_id = GROUP_ID if group else actor
        raw["message"]["chat"]["id"] = room_id
        raw["message"]["from"]["id"] = actor
        if quote is not None:
            raw["message"]["reply_to_message"] = deepcopy(quote)
        before = len(updates)
        await peer.adapter._Adapter__handle_update(peer, raw)  # pyright: ignore[reportAttributeAccessIssue]
        return next(
            (message for room, message in updates[before:] if room == room_id), None
        )

    proposal = "/转告到群@YawnBot 请周五带书，保留 <b> 原样。"
    confirm = "/确认转告"
    assert await say(proposal) is None  # Independent relay switch defaults off.
    monkeypatch.setenv(_FLAG, "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_MEMORY_ROOT", str(tmp_path))
    assert await say(proposal) is None  # Enrollment alone is not /start consent.
    db.add_all(
        TelegramPrivateAccess(bot_id=b, user_id=u, started_at=1)
        for b, u in ((600, TELEGRAM_ID), (600, member), (601, TELEGRAM_ID))
    )
    await db.commit()
    preview = await say(proposal)
    assert preview is not None
    assert (
        "合成群" in preview["text"] and "请周五带书，保留 <b> 原样。" in preview["text"]
    )
    assert not group_posts
    assert await say(confirm) is not None
    forged = deepcopy(preview)
    forged["from"]["id"] = 601
    await say(confirm, quote=forged)
    other_actor = deepcopy(preview)
    other_actor["chat"]["id"] = member
    await say(confirm, quote=other_actor, actor=member)
    await say(confirm, quote=forged, peer=second)
    assert not group_posts
    assert bridge.pending_for(-5) == []  # QQ cannot see a native open confirmation.
    result = await say(confirm, quote=preview)
    assert result is not None and "已发" in result["text"]
    (message,) = group_posts
    assert message["text"] == "〔Alice 让我转告〕请周五带书，保留 <b> 原样。"
    await say(confirm, quote=preview)
    assert group_posts == [message]
    rows = manage.audit_rows(-8)
    assert [
        (row["action"], row["source"], row["actor_id"], row["result"]) for row in rows
    ] == [
        ("bridge_post", "telegram_private_relay", "-5", "success"),
        ("bridge_post", "telegram_private_relay", "-5", "approved"),
    ]
    assert all("周五带书" not in str(row) for row in rows)
    assert manage.audit_rows(GROUP_ID) == []

    # Original private Agent tool, narrowed to post; the model only gets a receipt.
    from nonebot.adapters.telegram.event import Event, PrivateMessageEvent

    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.private.tools import (
        PrivateToolContext,
        execute_private_tool,
    )

    seq += 1
    ask_raw = _update("帮我转告：明天还书")
    ask_raw["message"]["message_id"] = seq
    ask = Event.parse_event(ask_raw)
    assert isinstance(ask, PrivateMessageEvent)
    (leaf,) = await relay.private_bridge_leaves(bot, ask)
    ctx = PrivateToolContext(
        None,
        -5,
        600,
        [],
        now_beijing(),
        tool_view={"group_bridge": leaf.tool},
        available=frozenset({"group_bridge"}),
        scoped_leaf_runners={"group_bridge": leaf.run},
    )
    start_at = len(updates)
    outcome = await execute_private_tool(
        "group_bridge", {"action": "post", "text": "明天还书"}, ctx
    )
    assert outcome["ok"] and outcome["result"]["needs_confirm"]
    assert not outcome["result"]["sent_to_group"]
    private_preview = updates[start_at:][-1][1]
    assert group_posts == [message]
    await say(confirm, quote=private_preview)
    assert "明天还书" in group_posts[-1]["text"]
    await _check_group_organizer(db, bot, tmp_path, monkeypatch, kind="todo")
    await _check_group_organizer(db, bot, tmp_path, monkeypatch, kind="note")
    await _check_group_organizer(db, bot, tmp_path, monkeypatch, kind="reminder")
    await _check_recent_digest(db, models, bot, roles, monkeypatch)
    await _check_bound_profile_erase(db, models, say, monkeypatch, bot)
    bridge.reset_for_tests()

    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "1")
    for uid, receiver_id in ((-5, "601"), (-3, "600"), (-5, None)):
        manage.audit(
            -8, actor_id=uid, actor_role="admin", source=relay._SOURCE,
            action="bridge_rename", result="success", receiver_bot_id=receiver_id,
            detail="不可见的旧回执",
        )
    audit = await say(f"/查看我的群代办记录 群={GROUP_ID}")
    assert audit and "转告：已办理" in audit["text"], audit
    assert all(
        value not in audit["text"]
        for value in ("修改群名", "明天还书", "message_id", "旧回执")
    )
    seq += 1
    rename = _update("请把群名改为合成读书会")
    rename["message"]["message_id"] = seq
    rename_in = Event.parse_event(rename)
    assert isinstance(rename_in, PrivateMessageEvent)
    (tool,) = await relay.private_bridge_leaves(bot, rename_in)
    assert tool.tool.name == "group_manage"
    ctx.tool_view = {"group_manage": tool.tool}
    ctx.available = frozenset({"group_manage"})
    ctx.scoped_leaf_runners = {"group_manage": tool.run}
    proposed = await execute_private_tool(
        "group_manage", {"action": "rename", "text": "合成读书会"}, ctx
    )
    assert proposed["ok"] and proposed["result"]["needs_confirm"] and not names
    rename_receipt = updates[-1][1]
    await say(confirm, quote=rename_receipt, actor=member)
    assert not names
    ack = await say(confirm, quote=rename_receipt)
    assert ack and "已修改" in ack["text"] and names == [(GROUP_ID, "合成读书会")]
    bridge.reset_for_tests()

    # Same private bridge, but publish only the original exact announcement;
    # a revoked per-group tool grant voids an already reviewed proposal.
    group_cfg = await db.get(models["GroupAgentConfig"], -8)
    initial_grants = group_cfg.tool_allowlist
    group_cfg.tool_allowlist = ["create_group_announcement"]
    await db.commit()
    original_posts = len(group_posts)
    notice = "周五的讨论会改到下午四点，请带笔记本。"
    announce = await say(f"/代发群公告 群={GROUP_ID} {notice}")
    assert announce and notice in announce["text"]
    group_cfg.tool_allowlist = []
    await db.commit()
    await say(confirm, quote=announce)
    assert len(group_posts) == original_posts
    group_cfg.tool_allowlist = ["create_group_announcement", "delete_group_notice"]
    await db.commit()
    seq += 1
    raw_notice = _update(f"请在绑定群发布公告：{notice}")
    raw_notice["message"]["message_id"] = seq
    event_notice = Event.parse_event(raw_notice)
    assert isinstance(event_notice, PrivateMessageEvent)
    (tool,) = await relay.private_bridge_leaves(bot, event_notice)
    assert tool.tool.name == "group_manage"
    ctx.tool_view = {"group_manage": tool.tool}
    ctx.scoped_leaf_runners = {"group_manage": tool.run}
    changed = await execute_private_tool(
        "group_manage", {"action": "announce", "content": "周五"}, ctx
    )
    assert not changed["result"]["proposed"]
    result_notice = await execute_private_tool(
        "group_manage", {"action": "announce", "content": notice}, ctx
    )
    assert result_notice["result"]["needs_confirm"]
    receipt_notice = updates[-1][1]
    await say(confirm, quote=receipt_notice, actor=member)
    assert len(group_posts) == original_posts
    confirmed = await say(confirm, quote=receipt_notice)
    assert confirmed and "公告已发" in confirmed["text"]
    await say(confirm, quote=receipt_notice)
    assert len(group_posts) == original_posts + 1
    assert group_posts[-1]["text"] == notice
    assert manage.load(-8)["telegram_notices"][-1]["content"] == notice
    notice_id = manage.load(-8)["telegram_notices"][-1]["notice_id"]
    assert notice_id in confirmed["text"]
    mine = await say("/查看我的群公告")
    assert mine and notice_id in mine["text"] and notice in mine["text"]
    theirs = await say("/查看我的群公告", actor=member)
    assert theirs and notice_id not in theirs["text"] and notice not in theirs["text"]
    other_delete = await say(f"/撤销我的群公告 {notice_id}", actor=member)
    assert other_delete and "没有这条公告" in other_delete["text"]
    seq += 1
    retract = _update(f"撤回我的绑定群公告 {notice_id}")
    retract["message"]["message_id"] = seq
    deletion_request = Event.parse_event(retract)
    assert isinstance(deletion_request, PrivateMessageEvent)
    (tool,) = await relay.private_bridge_leaves(bot, deletion_request)
    ctx.tool_view = {"group_manage": tool.tool}
    ctx.scoped_leaf_runners = {"group_manage": tool.run}
    proposal_delete = await execute_private_tool(
        "group_manage", {"action": "delete_notice", "notice_id": notice_id}, ctx
    )
    assert proposal_delete["result"]["needs_confirm"] and not deleted
    withdrawal = updates[-1][1]
    assert notice_id in withdrawal["text"] and "不可恢复" in withdrawal["text"]
    await say(confirm, quote=withdrawal, actor=member)
    assert not deleted
    await say(confirm, quote=withdrawal)
    await say(confirm, quote=withdrawal)
    assert deleted == [(GROUP_ID, group_posts[-1]["message_id"])]
    assert not manage.load(-8)["telegram_notices"]
    group_cfg.tool_allowlist = initial_grants
    await db.commit()
    bridge.reset_for_tests()

    # Same scoped relay engine for documents; paths, forwarded files, unknown size,
    # over-limit files and a different uploader never reach Telegram's sendDocument.
    source = deepcopy(_update("private")["message"])
    del source["text"]
    source["document"] = {
        "file_id": "native-doc-ref",
        "file_unique_id": "unique-doc",
        "file_name": "读书会.txt",
        "file_size": 200,
        "mime_type": "text/plain",
    }
    for changes in (
        {"chat": {"type": "private", "id": member}},
        {"has_protected_content": True},
        {"forward_date": 1},
        {
            "forward_origin": {
                "type": "hidden_user",
                "date": 1,
                "sender_user_name": "other",
            }
        },
    ):
        rejected_doc = await say("/文件到群", quote={**source, **changes})
        assert rejected_doc and "只接受" in rejected_doc["text"]
    invalid = deepcopy(source)
    invalid["document"]["file_size"] = 2**30
    denial = await say("/文件到群", quote=invalid)
    assert denial is not None and "超限" in denial["text"]
    assert not documents
    doc = await say("/文件到群", quote=source)
    assert doc and "读书会.txt" in doc["text"] and "200 字节" in doc["text"]
    await say(confirm, quote=doc)
    await say(confirm, quote=doc)
    assert documents == [(GROUP_ID, "native-doc-ref")]
    # A group-origin preview is not a private confirmation even if receipts collide.
    preview_to_self = await say("/转到我的私聊 这周一起读书", group=True)
    assert preview_to_self and "只会" in preview_to_self["text"]
    fake_read = {**preview_to_self, "chat": {"id": TELEGRAM_ID, "type": "private"}}
    before = len(updates)
    await say(confirm, quote=fake_read)
    assert not any("从「合成群」" in result["text"] for _, result in updates[before:])
    delivery = await _confirm_handoff_with_original_agent(
        say, confirm, preview_to_self, updates, before, monkeypatch=monkeypatch
    )
    bridge.reset_for_tests()
    await _check_group_followups(db, bot)
    prior_posts = len(group_posts)
    done = "/完成私聊代办"
    unknown = await say(done, quote={**delivery, "message_id": 999999})
    assert unknown and "未找到" in unknown["text"]
    second_group = await say(f"{done} 群={_SECOND_GROUP}", quote=delivery)
    assert second_group and "已标记办结" not in second_group["text"]
    ack = await say(done, quote=delivery)
    assert ack and "已标记办结" in ack["text"]
    await say(done, quote=delivery)
    assert len(group_posts) == prior_posts
    await _check_group_followups(db, bot, status="办完了")
    await _check_handoff_tool(say, bot, updates, tmp_path, monkeypatch)
    await _check_ask_flow(
        say, bot, group_posts, factory, monkeypatch, member=member, updates=updates
    )
    result = await _memory_control(
        bot, "向绑定群共享我的爱好：围棋", {"action": "share", "keys": ["hobby"]}
    )
    assert result["needs_confirm"] and not result["shared"]
    link_preview = updates[-1][1]
    assert "围棋" in link_preview["text"]
    assert not (await _memory_control(bot, "查看我的记忆互通设置", {"action": "view"}))[
        "has_shared_note"
    ]
    await say(confirm, quote=link_preview)
    assert (await _memory_control(bot, "查看我的记忆互通设置", {"action": "view"}))[
        "has_shared_note"
    ]
    assert (await _memory_control(bot, "撤销绑定群共享记忆", {"action": "unshare"}))[
        "revoked"
    ]
    link = await say("/共享群记忆 我喜欢蓝色")
    assert link and "我喜欢蓝色" in link["text"]
    await say(confirm, quote=link)
    own = await say("/我的互通记忆", group=True)
    assert own and "我喜欢蓝色" in own["text"]
    separate = await say("/我的互通记忆", actor=member, group=True)
    assert separate and "我喜欢蓝色" not in separate["text"]
    roles[TELEGRAM_ID] = "member"
    revoked = await say("/撤销共享记忆")
    assert revoked and "已撤销" in revoked["text"]
    roles[TELEGRAM_ID] = "creator"
    cleared = await say("/我的互通记忆", group=True)
    assert cleared and "我喜欢蓝色" not in cleared["text"]
    checked_posts = list(group_posts)  # Below checks only future plain-text posts.
    bridge.reset_for_tests()

    preview = await say(proposal)
    assert preview is not None
    await say("/取消转告", quote=preview)
    await say(confirm, quote=preview)
    assert group_posts == checked_posts
    preview = await say(proposal)
    assert preview is not None
    roles[600] = "member"
    await say(confirm, quote=preview)
    assert group_posts == checked_posts
    roles[600] = "administrator"
    preview = await say(proposal)
    assert preview is not None
    send_guarded = cls.send_guarded_group_agent_text

    async def revoke_membership(
        adapter: Adapter, *args: Any, **kwargs: Any
    ) -> int | None:
        roles[TELEGRAM_ID] = "member"
        return await send_guarded(adapter, *args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(cls, "send_guarded_group_agent_text", revoke_membership)
        denied = await say(confirm, quote=preview)
    assert denied is not None and "授权已变更" in denied["text"]
    assert group_posts == checked_posts
    roles[TELEGRAM_ID] = "creator"
    manage.set_policy(-8, {"allow_relay": False}, actor="fixture")
    await say(confirm, quote=preview)
    assert group_posts == checked_posts
    (tmp_path / "group" / "-8.json").write_text("invalid JSON", encoding="utf-8")
    rejected = await say(proposal)
    assert rejected is not None and "无法验证" in rejected["text"]
    assert group_posts == checked_posts
    assert not (tmp_path / "private-qq").exists()
    assert (
        await db.scalar(select(func.count()).select_from(models["GroupAgentMessage"]))
        == 0
    )
    await _verify_explicit_target(bot, say, group_posts, monkeypatch=monkeypatch)
    bridge.reset_for_tests()


async def _check_group_organizer(  # noqa: PLR0915 - write, replay and revocation
    db: Any, bot: Bot, root: Path, monkeypatch: pytest.MonkeyPatch, *, kind: str
) -> None:
    from nonebot.adapters.telegram.event import Event, GroupMessageEvent

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import relay
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        load_telegram_private_agenda,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.notes import (
        run_scoped_notes,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext

    command = {
        "todo": "记到我的待办",
        "note": "记到我的笔记",
        "reminder": "20 分钟后私聊提醒我",
    }[kind]
    raw = _update(f"@YawnBot {command}：复习数学", chat_type="supergroup")
    raw["message"]["chat"]["id"] = GROUP_ID
    event = Event.parse_event(raw)
    assert isinstance(event, GroupMessageEvent)
    incoming = incoming_from_telegram(event)
    assert incoming is not None
    identity = await relay._identity(bot, event)
    assert identity is not None
    scope = TelegramTextHistoryKey(600, identity)
    store = root / kind
    store.mkdir()
    if kind == "todo":
        assert provision_telegram_private_agenda(store, scope, ())
    enabled = True

    async def allowed() -> bool:
        return enabled

    with monkeypatch.context() as mp:
        setting = {"todo": "AGENDA", "note": "PROFILE", "reminder": "REMINDERS"}[kind]
        mp.setenv(f"YAWN_TELEGRAM_PRIVATE_PILOT_{setting}_ROOT", str(store))
        if kind == "note":
            mp.setattr(private_agent_config, "private_agent_enabled", True)
            mp.setattr(private_agent_config, "private_agent_auto_reply", True)
        if kind == "reminder":
            assert "add_to_my_assistant" not in await relay.group_bridge_bindings(
                bot, event, incoming, allowed
            )
            mp.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS", "1")
            mp.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
            mp.setattr(private_agent_config, "private_agent_proactive", True)
        binding = (await relay.group_bridge_bindings(bot, event, incoming, allowed))[
            "add_to_my_assistant"
        ]
        ctx = ToolExecutionContext(
            bot=None,
            group_id=-8,
            actor_user_id=-5,
            session=db,
            actor_can_manage=False,
            capabilities=BotGroupCapabilities(
                role="admin", can_manage=False, actions=frozenset()
            ),
        )
        assert await binding.available()
        assert binding.execute is not None
        with pytest.raises(PermissionError):
            await binding.execute({"kind": kind, "content": "不是本人的原话"}, ctx)
        request: dict[str, Any] = {"kind": kind, "content": "复习数学"}
        if kind == "reminder":
            request["in_minutes"] = 20
            with pytest.raises(PermissionError):
                await binding.execute({**request, "in_minutes": 21}, ctx)
        result = await binding.execute(request, ctx)
        assert result.result["saved"] == kind
        assert "复习数学" not in str(result.result)
        if kind == "todo":
            items = load_telegram_private_agenda(store, scope)
            assert items is not None
            assert [item.title for item in items] == ["复习数学"]
        elif kind == "note":
            now = now_beijing()
            run_scoped_notes(
                store,
                scope,
                {"action": "add", "content": "私聊写的笔记"},
                now,
                event.message_id,
            )
            result = run_scoped_notes(store, scope, {"action": "list"}, now, 1)
            assert [note["content"] for note in result["notes"]] == [
                "私聊写的笔记",
                "复习数学",
            ]
        else:
            await _assert_private_reminder_delivery(store, scope, bot, mp)
        from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

        with pytest.raises(ToolError, match=r"已经添加|已处理|已经设置过"):
            await binding.execute(request, ctx)
        if kind == "note":
            mp.delenv("YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT")
        elif kind == "reminder":
            mp.delenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND")
        else:
            enabled = False
        assert not await binding.available()
        with pytest.raises(PermissionError):
            await binding.execute(request, ctx)


async def _confirm_handoff_with_original_agent(  # noqa: PLR0913 - relay fixture
    say: Any,
    confirm: str,
    preview: Any,
    updates: Any,
    before: int,
    *,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.private.prompt import (
        PRIVATE_HANDOFF_NOTICE,
        PRIVATE_HANDOFF_TURN,
    )

    reply = "我们把这周一起读书的时间定在周五，怎么样？"
    recorded = Mock()

    async def completion(messages: Any, tools: Any, *, tool_choice: str) -> Any:
        content = "\n".join(str(row.get("content")) for row in messages)
        assert PRIVATE_HANDOFF_NOTICE in content and PRIVATE_HANDOFF_TURN in content
        assert "这周一起读书" in content
        assert not tools and tool_choice == "none"
        return ChatCompletionMessage(role="assistant", content=reply)

    run = AsyncMock(side_effect=completion)
    with monkeypatch.context() as mp:
        mp.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
        mp.setattr(boot, "_complete", run)
        mp.setattr(
            boot,
            "installed_private_pilot",
            lambda: SimpleNamespace(record_handoff_delivery=recorded),
        )
        ack = await say(confirm, quote=preview, group=True)
        assert ack and "你本人的私聊" in ack["text"] and reply not in ack["text"]
        await say(confirm, quote=preview, group=True)
    run.assert_awaited_once()
    recorded.assert_called_once()
    key, notice, delivered = recorded.call_args.args
    assert key.actor.user.platform_id == str(TELEGRAM_ID)
    assert PRIVATE_HANDOFF_NOTICE in notice and delivered == reply
    (result,) = [
        message
        for room, message in updates[before:]
        if room == TELEGRAM_ID and message["text"] == reply
    ]
    return result


async def _check_handoff_tool(
    say: Any, bot: Bot, updates: Any, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from nonebot.adapters.telegram.event import Event, GroupMessageEvent
    from openai.types.chat import ChatCompletionMessage

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import relay
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )

    raw = _update("查看我的待办", chat_type="supergroup")
    raw["message"]["chat"]["id"] = GROUP_ID
    event = Event.parse_event(raw)
    assert isinstance(event, GroupMessageEvent)
    actor = await relay._identity(bot, event)
    assert actor is not None
    key = TelegramTextHistoryKey(int(bot.self_id), actor)
    scoped = root / "handoff-agenda"
    scoped.mkdir()
    label = "只在本人待办中的测试记录"
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
    )

    assert provision_telegram_private_agenda(
        scoped, key, (TelegramAgendaItem(1, "task", label, due_at=None, done=False),)
    )

    async def completion(messages: Any, tools: Any, *, tool_choice: str) -> Any:
        assert [tool["function"]["name"] for tool in tools] == ["todos"]
        assert tool_choice == "auto"
        last_tool = [row for row in messages if row["role"] == "tool"]
        if not last_tool:
            assert label not in str(messages)
            return ChatCompletionMessage.model_validate(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "type": "function",
                            "id": "handoff-todo",
                            "function": {
                                "name": "todos",
                                "arguments": '{"action":"list"}',
                            },
                        },
                        {
                            "type": "function",
                            "id": "handoff-forged",
                            "function": {
                                "name": "todos",
                                "arguments": '{"action":"delete"}',
                            },
                        },
                    ],
                }
            )
        results = [json.loads(row["content"]) for row in last_tool]
        assert results[0]["result"]["todos"][0]["content"] == label
        assert not results[1]["ok"]
        return ChatCompletionMessage(role="assistant", content=label)

    with monkeypatch.context() as mp:
        mp.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
        mp.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT", str(scoped))
        run = AsyncMock(side_effect=completion)
        mp.setattr(boot, "_complete", run)
        sent_at = len(updates)
        preview = await say("/转到我的私聊 查看我的待办", group=True)
        assert preview and label not in preview["text"]
        await say("/确认转告", quote=preview, group=True)
        assert len(run.await_args_list) == len(("工具调用", "最终回复"))
        assert [room for room, row in updates[sent_at:] if label in row["text"]] == [
            TELEGRAM_ID
        ]


async def _check_ask_flow(  # noqa: PLR0913, PLR0915 - fresh reply batching fixture
    say: Any,
    bot: Bot,
    group_posts: Any,
    factory: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    member: int,
    updates: Any,
) -> None:
    from nonebot.adapters.telegram.event import Event, GroupMessageEvent

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import dialogue
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import asks

    monkeypatch.setattr(asks, "get_session", factory)
    monkeypatch.setattr(dialogue, "get_session", factory)
    count = len(group_posts)
    preview = await say("/代问到群 谁周五有空？")
    assert preview and "谁周五有空" in preview["text"]
    assert len(group_posts) == count
    await say("/确认转告", quote=preview)
    (posted,) = group_posts[count:]
    assert "谁周五有空" in posted["text"] and "引用回复" in posted["text"]

    raw = _update("周五我有空", chat_type="supergroup")
    raw["message"]["chat"]["id"] = GROUP_ID
    raw["message"]["message_id"] = posted["message_id"] + 1
    raw["message"]["from"]["id"] = member
    raw["message"]["reply_to_message"] = deepcopy(posted)
    event = Event.parse_event(deepcopy(raw))
    assert isinstance(event, GroupMessageEvent)
    incoming = incoming_from_telegram(event)
    assert incoming
    with monkeypatch.context() as mp:
        mp.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
        mp.setattr(asks.bridge, "reply_batch_seconds", lambda: 0)
        # Hold the original batch window until both replies are collected.
        from unittest.mock import AsyncMock

        real_delivery = asks.deliver_answers
        pending = AsyncMock(return_value=False)
        mp.setattr(asks, "deliver_answers", pending)
        await dialogue.respond_to_native_group_text(bot, event)
        (work,) = asks._delivery_tasks.values()
        await work
        assert pending.await_args is not None
        scope = pending.await_args.args[1]
        assert scope.actor.platform_id == str(TELEGRAM_ID)
        assert not await asks.capture_reply(
            bot, event, incoming, group_id=-8, user_id=-3
        )
        raw["message"]["message_id"] += 1
        another = Event.parse_event(raw)
        assert isinstance(another, GroupMessageEvent)
        await dialogue.respond_to_native_group_text(bot, another)
        (work,) = asks._delivery_tasks.values()
        await work

        before = len(updates)
        mp.delenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND")
        assert not await real_delivery(bot, scope)
        assert len(updates) == before
        mp.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
        assert await real_delivery(bot, scope)
        assert not await real_delivery(bot, scope)
        ((chat, delivery),) = updates[before:]
        expected_replies = 2
        assert chat == TELEGRAM_ID
        assert delivery["text"].count("周五我有空") == expected_replies
    (group_ask,) = asks.ask_progress(-8, bot.self_id, -5)
    assert group_ask["replies"] == expected_replies
    assert "周五我有空" not in str(group_ask)
    assert not asks.ask_progress(-8, bot.self_id, -3)
    assert not asks.ask_progress(-8, "601", -5)
    reply = await say("/查看群代问回复")
    assert reply and "周五我有空" in reply["text"]
    not_yours = await say("/查看群代问回复", actor=member)
    assert not_yours and "周五我有空" not in not_yours["text"]


async def _check_group_followups(
    db: Any, bot: Bot, *, status: str = "已经私聊他了"
) -> None:
    from dataclasses import replace

    from nonebot.adapters.telegram.event import Event, GroupMessageEvent

    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import relay
    from src.plugins.yawn_core.yawn_agent.group import group_manage as manage
    from src.plugins.yawn_core.yawn_agent.group.capabilities import BotGroupCapabilities
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext

    for group_id, actor_id, other_bot in ((-8, -3, 600), (-8, -5, 601), (-81, -5, 600)):
        manage.audit(
            group_id,
            actor_id=actor_id,
            actor_role="owner",
            source=relay._SOURCE,
            action="bridge_handoff",
            result="success",
            target_id=other_bot,
            detail="不公开的回执",
        )
    raw = _update("@YawnBot 查一下我的私聊代办进度", chat_type="supergroup")
    raw["message"]["chat"]["id"] = GROUP_ID
    event = Event.parse_event(raw)
    assert isinstance(event, GroupMessageEvent)
    incoming = incoming_from_telegram(event)
    assert incoming is not None
    enabled = True

    async def allowed() -> bool:
        return enabled

    bindings = await relay.group_bridge_bindings(bot, event, incoming, allowed)
    assert set(bindings) == {"my_private_followups"}
    binding = bindings["my_private_followups"]
    context = ToolExecutionContext(
        bot=None,
        group_id=-8,
        actor_user_id=-5,
        session=db,
        actor_can_manage=False,
        capabilities=BotGroupCapabilities(
            role="admin", can_manage=False, actions=frozenset()
        ),
    )
    assert await binding.available()
    assert binding.execute is not None
    result = (await binding.execute({}, context)).result
    (row,) = result["moved_to_private"]
    assert set(row) == {"when", "status"}
    assert row["status"] == status
    assert "这周一起读书" not in str(result)
    for peer in (replace(context, actor_user_id=-3), replace(context, group_id=-81)):
        with pytest.raises(PermissionError):
            await binding.execute({}, peer)
    enabled = False
    assert not await binding.available()
    with pytest.raises(PermissionError):
        await binding.execute({}, context)


async def _assert_private_reminder_delivery(
    root: Path, scope: Any, bot: Bot, mp: pytest.MonkeyPatch
) -> None:
    from datetime import datetime
    from unittest.mock import AsyncMock

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import delivery
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        reminders as reminder,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.profile import (
        TelegramPrivateRecord,
        read_telegram_private_record,
    )

    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.REMINDERS)
    assert record is not None
    (task,) = record["reminders"]
    assert task.get("mode", "notify") == "notify"
    due = datetime.fromisoformat(task["due"])
    wires = []

    async def send(_self: Any, msg: Any, *, before_attempt: Any) -> str:
        assert await before_attempt()
        wires.append((msg.target, msg.text))
        return "79"

    mp.setattr(delivery.TelegramTextOutbound, "send_guarded_private_text", send)
    assert (
        await reminder.dispatch_telegram_private_reminders(
            root, scope, bot, due, AsyncMock(return_value=True)
        )
        == 1
    )
    assert wires == [(scope.actor.user, "⏰ 提醒：复习数学")]


async def _seed_other_group(db: Any, models: Any) -> None:
    group_key = -18
    db.add(
        models["BotGroup"](
            group_id=group_key, platform="telegram", platform_id=str(_SECOND_GROUP)
        )
    )
    await db.flush()
    db.add_all(
        [
            models["UserGroup"](group_id=group_key, user_id=-5),
            models["GroupAgentConfig"](group_id=group_key),
            models["GroupFeature"](
                group_id=group_key, feature="group_agent", enabled=True
            ),
        ]
    )
    await db.commit()


def _select_both(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot.adapter, "_capture_target", None)
    monkeypatch.setattr(
        bot.adapter,
        "_capture_targets",
        ((bot.self_id, GROUP_ID), (bot.self_id, _SECOND_GROUP)),
    )
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID, _SECOND_GROUP))


async def _verify_explicit_target(
    bot: Bot,
    say: Any,
    group_posts: Any,
    *,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _select_both(bot, monkeypatch)
    count = len(group_posts)
    ambiguous = await say("/转告到群 明天带笔")
    assert ambiguous and "群=" in ambiguous["text"]
    unknown = await say("/转告到群 群=-444 明天带笔")
    assert unknown and "无法验证" in unknown["text"]
    selected = await say(f"/转告到群 群={_SECOND_GROUP} 明天带笔")
    assert selected and "第二个合成群" in selected["text"]
    assert len(group_posts) == count
    quoted = deepcopy(selected)
    quoted["text"] = f"伪造引用内容里的群：{GROUP_ID}"
    sent = await say("/确认转告", quote=quoted)
    assert sent and "已发" in sent["text"]
    assert len(group_posts) == count + 1
    assert group_posts[-1]["chat"]["id"] == _SECOND_GROUP
    assert group_posts[-1]["text"] == "〔Alice 让我转告〕明天带笔"
    await say("/确认转告", quote=selected)
    assert len(group_posts) == count + 1


async def _check_recent_digest(
    db: Any,
    models: dict[str, Any],
    bot: Bot,
    roles: dict[int, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from nonebot.adapters.telegram.event import Event, PrivateMessageEvent

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        group_recent,
        relay,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.memory.scope import (
        SCOPED_GROUP_VISIBILITY,
        TelegramMemoryReceiver,
    )
    from src.plugins.yawn_core.yawn_agent.private.tools import (
        PrivateToolContext,
        execute_private_tool,
    )

    ask = Event.parse_event(_update("绑定群最近聊了什么？"))
    assert isinstance(ask, PrivateMessageEvent)
    assert await relay.private_group_recent_scope(bot, ask) is None
    with monkeypatch.context() as mp:
        mp.setenv(group_recent.GROUP_RECENT_FLAG, "1")
        mp.setenv("TELEGRAM_GROUP_AGENT_CONTEXT", "1")
        own = TelegramMemoryReceiver(-8, -4, 600, GROUP_ID)
        other = TelegramMemoryReceiver(-8, -9, 601, GROUP_ID)
        model = models["AgentMemory"]
        now = now_beijing()
        db.add_all(
            [
                model(
                    group_id=-8,
                    scope=scope,
                    visibility=SCOPED_GROUP_VISIBILITY,
                    memory_key=key,
                    content=content,
                    related_user_ids=[-5, -3],
                    expires_at=expiry,
                )
                for scope, key, content, expiry in (
                    (
                        own.memory_scope,
                        "tg_daily:2026-12-01:932",
                        "聊了读书计划 12345678。",
                        now + timedelta(days=1),
                    ),
                    (
                        other.memory_scope,
                        "tg_daily:2026-12-02",
                        "不读另一个 Bot",
                        now + timedelta(days=1),
                    ),
                    (
                        "group",
                        "daily:2026-12-03",
                        "不读旧 QQ 摘要",
                        now + timedelta(days=1),
                    ),
                    (
                        own.memory_scope,
                        "tg_daily:2026-12-04",
                        "不读过期摘要",
                        now - timedelta(days=1),
                    ),
                )
            ]
        )
        await db.commit()
        candidate = await relay.private_group_recent_scope(bot, ask)
        assert candidate is not None
        leaf, before_delivery = candidate
        ctx = PrivateToolContext(
            None,
            -5,
            600,
            [],
            now,
            tool_view={"group_recent": leaf.tool},
            available=frozenset({"group_recent"}),
            scoped_leaf_runners={"group_recent": leaf.run},
        )
        denied = await execute_private_tool("group_recent", {"group": "其他群"}, ctx)
        assert not denied["ok"]
        result = await execute_private_tool("group_recent", {"group": "绑定群"}, ctx)
        assert result["result"]["summaries"] == [
            {"period": "2026-12-01", "summary": "聊了读书计划 [号码]。"},
        ]
        assert await before_delivery()
        assert (
            await _memory_control(
                bot, "私聊不再提绑定群", {"action": "mute_group", "group": "绑定群"}
            )
        )["muted"]
        assert not await before_delivery()
        assert await relay.private_group_recent_scope(bot, ask) is None
        assert (
            await _memory_control(
                bot, "私聊恢复提绑定群", {"action": "unmute_group", "group": "绑定群"}
            )
        )["visible"]
        assert not (
            await _memory_control(
                bot, "关闭私聊群摘要", {"action": "group_talk", "on": False}
            )
        )["visible"]
        assert await relay.private_group_recent_scope(bot, ask) is None
        assert (
            await _memory_control(
                bot, "开启私聊群摘要", {"action": "group_talk", "on": True}
            )
        )["visible"]
        assert await before_delivery()
        mp.setitem(roles, 301, "left")
        assert not await before_delivery()


async def _memory_control(bot: Bot, text: str, args: dict[str, Any]) -> dict[str, Any]:
    from nonebot.adapters.telegram.event import Event, PrivateMessageEvent

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import relay
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.private.tools import (
        PrivateToolContext,
        execute_private_tool,
    )

    event = Event.parse_event(_update(text))
    assert isinstance(event, PrivateMessageEvent)
    (leaf,) = await relay.private_bridge_leaves(bot, event)
    name = "memory_link"
    assert leaf.tool.name == name
    ctx = PrivateToolContext(
        None,
        -5,
        600,
        [],
        now_beijing(),
        tool_view={name: leaf.tool},
        available=frozenset({name}),
        scoped_leaf_runners={name: leaf.run},
    )
    denied = await execute_private_tool(name, {**args, "group": "别的群"}, ctx)
    assert not denied["ok"]
    outcome = await execute_private_tool(name, args, ctx)
    assert outcome["ok"], outcome
    return outcome["result"]


async def _check_bound_profile_erase(  # noqa: PLR0915
    db: Any,
    models: dict[str, Any],
    say: Any,
    monkeypatch: pytest.MonkeyPatch,
    bot: Bot,
) -> None:
    """One authenticated private preview; never send the result to the group."""
    from unittest.mock import AsyncMock

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.profile_tools import (
        SWITCH,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import group_recent
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.personal import (
        personal_fact_scope,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.memory import (
        filters as group_memory_filters,
    )
    from src.plugins.yawn_core.yawn_agent.memory import (
        link as memory_link,
    )
    from src.plugins.yawn_core.yawn_agent.memory import (
        self_service as memory_self,
    )
    from src.plugins.yawn_core.yawn_agent.memory.scope import (
        TelegramMemoryReceiver,
    )
    from src.plugins.yawn_core.yawn_agent.private import memory as private_memory
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    receiver = TelegramMemoryReceiver(-8, -4, 600, GROUP_ID)
    other = TelegramMemoryReceiver(-8, -9, 601, GROUP_ID)
    await _seed_other_group(db, models)
    second = TelegramMemoryReceiver(-18, -4, 600, _SECOND_GROUP)
    other_cfg = await db.get(models["GroupAgentConfig"], -18)
    other_cfg.tool_allowlist = ["get_person_profile", "forget_about_me"]
    cfg = await db.get(models["GroupAgentConfig"], -8)
    original = cfg.tool_allowlist
    cfg.tool_allowlist = ["get_person_profile", "forget_about_me"]
    db.add_all(
        models["AgentBotBond"](
            group_id=-8, bot_id=bot_id, user_id=user_id, member_calls_bot=nickname
        )
        for bot_id, user_id, nickname in (
            (-4, -5, "小眠"),
            (-9, -5, "另一机器人"),
            (-4, -3, "另一成员"),
        )
    )
    now = now_beijing()
    for destination, who, content in (
        (receiver, -5, "钢琴、绘画"),
        (other, -5, "钢琴另一机器人"),
        (receiver, -3, "钢琴另一成员"),
    ):
        await memory_self.remember_member_fact(
            db, -8, who, "skill", content, now=now, receiver=destination
        )
    await memory_self.remember_member_fact(
        db, -18, -5, "skill", "钢琴伴奏、写作", now=now, receiver=second
    )
    await private_memory.remember(
        db, -5, "skill", "钢琴曲", now=now, memory_scope=personal_fact_scope(600)
    )
    await db.commit()
    provider = AsyncMock(
        side_effect=AssertionError("memory command text must not leave the bot")
    )
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    with monkeypatch.context() as mp:
        mp.setattr(boot, "get_session", factory)
        for flag in (
            group_recent.GROUP_RECENT_FLAG,
            SWITCH,
            "TELEGRAM_GROUP_AGENT_CONTEXT",
        ):
            mp.setenv(flag, "1")
        matcher = boot.install_configured_telegram_private_pilot(
            register_private_text_pilot, complete=provider
        )
        assert matcher is not None
        try:
            request = f"/查我的记忆 绑定群 群={GROUP_ID} 关系"
            hidden = await say(request)
            assert hidden and "小眠" not in hidden["text"]
            cfg.tool_allowlist = [*cfg.tool_allowlist, "get_my_relationship"]
            await db.commit()
            view = await say(request)
            assert view and "你叫我 小眠" in view["text"]
            assert "另一" not in view["text"]
            preview = await say(f"/预览忘记 绑定群 群={GROUP_ID} 全部")
            assert preview and "小眠" not in preview["text"]
            query = f"私聊和绑定群 群={GROUP_ID} 钢琴"
            listing = await say("/查我的记忆 " + query)
            assert (
                listing and "钢琴曲" in listing["text"] and "绘画" in listing["text"]
            ), listing
            assert "另一" not in listing["text"]
            preview = await say("/预览忘记 " + query)
            assert preview and "涉及 2 条" in preview["text"]
            mp.setenv(SWITCH, "0")
            refused = await say("/确认忘记", quote=preview)
            assert refused and "重新" in refused["text"]
            mp.setenv(SWITCH, "1")
            _select_both(bot, mp)
            duplicate = await say(f"/查我的记忆 绑定群 群={GROUP_ID},{GROUP_ID} 钢琴")
            assert duplicate and "钢琴" not in duplicate["text"]
            combined = f"私聊和绑定群 群={GROUP_ID},{_SECOND_GROUP} 钢琴"
            both = await say("/查我的记忆 " + combined)
            assert both and all(
                item in both["text"]
                for item in ("钢琴曲", "写作", str(GROUP_ID), str(_SECOND_GROUP))
            ), both
            assert "另一" not in both["text"]
            preview = await say("/预览忘记 " + combined)
            assert preview and "涉及 3 条" in preview["text"]
            # Revocation on just one selected group invalidates the entire batch.
            other_cfg.tool_allowlist = ["get_person_profile"]
            await db.commit()
            refused = await say("/确认忘记", quote=preview)
            assert refused and "重新" in refused["text"]
            other_cfg.tool_allowlist = ["get_person_profile", "forget_about_me"]
            await db.commit()
            preview = await say("/预览忘记 " + combined)
            assert preview and "涉及 3 条" in preview["text"]
            result = await say("/确认忘记", quote=preview)
            assert result and "已处理 3 条" in result["text"], result
            async with factory() as fresh:
                facts = await memory_self._subject_rows(
                    fresh, -8, -5, receiver=receiver
                )
                assert facts["skill"].content == "绘画"
                more = await memory_self._subject_rows(
                    fresh, -18, -5, receiver=second
                )
                assert more["skill"].content == "写作"
                others = await memory_self._subject_rows(fresh, -8, -5, receiver=other)
                assert others["skill"].content == "钢琴另一机器人"
                member = await memory_self._subject_rows(
                    fresh, -8, -3, receiver=receiver
                )
                assert member["skill"].content == "钢琴另一成员"
                rules = await group_memory_filters.load_filters(
                    fresh, receiver, {-5}, now
                )
                assert memory_link.suppressed(
                    -5,
                    "skill",
                    "钢琴",
                    now=now,
                    scope="group",
                    group_id=-8,
                    state=rules[-5],
                )
            provider.assert_not_awaited()
        finally:
            matcher.destroy()
            cfg.tool_allowlist = original
            await db.commit()
