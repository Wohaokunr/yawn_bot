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


@pytest.mark.asyncio
async def test_registered_relay_requires_bound_human_review(  # noqa: C901, PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, core: Any
) -> None:
    from src.plugins.yawn_core.data_models.global_user_feature import GlobalUserFeature
    from src.plugins.yawn_core.data_models.telegram_private_access import (
        TelegramPrivateAccess,
    )
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer
    from src.plugins.yawn_core.yawn_agent import agent_bridge as bridge
    from src.plugins.yawn_core.yawn_agent import group_manage as manage
    from src.plugins.yawn_core.yawn_agent import (
        private_store,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_relay as relay,
    )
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
            assert chat == GROUP_ID
            uid = int(data["user_id"])
            result: Any = _get_member_payload(roles[uid], uid)
            result["user"]["is_bot"] = uid in {600, 601}
        elif method == "getChat":
            assert chat == GROUP_ID
            result = {
                "id": chat,
                "type": "supergroup",
                "title": "合成群",
                "accent_color_id": 0,
                "max_reaction_count": 1,
            }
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
            assert chat in {GROUP_ID, TELEGRAM_ID, member}
            seq += 1
            result = _update(
                data["text"], chat_type="supergroup" if chat == GROUP_ID else "private"
            )["message"]
            result["message_id"] = seq
            result["chat"]["id"] = chat
            result["from"] = {
                "id": transport_bot,
                "is_bot": True,
                "first_name": "TestBot",
            }
            updates.append((chat, result))
            if chat == GROUP_ID:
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

    from src.plugins.yawn_core.yawn_agent.context import now_beijing
    from src.plugins.yawn_core.yawn_agent.private_tools import (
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
    await _check_recent_digest(db, models, bot, roles, monkeypatch)
    bridge.reset_for_tests()

    monkeypatch.setenv("TELEGRAM_GROUP_MANAGE", "1")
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
    own_ack = await say(confirm, quote=preview_to_self, group=True)
    assert own_ack and "你本人的私聊" in own_ack["text"]
    assert any(
        room == TELEGRAM_ID and "从「合成群」" in result["text"]
        for room, result in updates[before:]
    )
    bridge.reset_for_tests()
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
    bridge.reset_for_tests()


async def _check_recent_digest(
    db: Any,
    models: dict[str, Any],
    bot: Bot,
    roles: dict[int, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from nonebot.adapters.telegram.event import Event, PrivateMessageEvent

    from src.plugins.yawn_core.yawn_agent import telegram_private_relay as relay
    from src.plugins.yawn_core.yawn_agent.context import now_beijing
    from src.plugins.yawn_core.yawn_agent.group_memory_scope import (
        SCOPED_GROUP_VISIBILITY,
        TelegramMemoryReceiver,
    )
    from src.plugins.yawn_core.yawn_agent.private_tools import (
        PrivateToolContext,
        execute_private_tool,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_group_recent import (
        GROUP_RECENT_FLAG,
    )

    ask = Event.parse_event(_update("绑定群最近聊了什么？"))
    assert isinstance(ask, PrivateMessageEvent)
    assert await relay.private_group_recent_scope(bot, ask) is None
    with monkeypatch.context() as mp:
        mp.setenv(GROUP_RECENT_FLAG, "1")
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
        mp.setitem(roles, 301, "left")
        assert not await before_delivery()
