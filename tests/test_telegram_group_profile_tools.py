"""Scoped native ingest, original QQ memory tools, and schema rollback, offline."""

from __future__ import annotations

import importlib.util
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import create_engine, select
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import (
    GROUP_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_shared_todo import _call, _proposal
from test_telegram_private_transport import TELEGRAM_ID, core, request_adapter

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = ["capture_db", "core"]

PEER = 301
TREE = Path(__file__).resolve().parents[1]


def test_migration_preserves_old_edges_and_refuses_to_drop_native_provenance() -> None:
    path = (
        TREE
        / "data/nonebot_plugin_orm/migrations/yawn_core"
        / "d1824f96ab33_scope_group_relations.py"
    )
    spec = importlib.util.spec_from_file_location("scoped_edge_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as db, Operations.context(MigrationContext.configure(db)):
        db.exec_driver_sql(
            "CREATE TABLE yawn_core_agentrelation (id INTEGER PRIMARY KEY, "
            "group_id INTEGER,subject_user_id INTEGER,object_user_id INTEGER,"
            "relation_type TEXT, CONSTRAINT uq_agent_relation_edge UNIQUE "
            "(group_id,subject_user_id,object_user_id,relation_type))"
        )
        db.exec_driver_sql(
            "INSERT INTO yawn_core_agentrelation VALUES(1,1,10,20,'同学')"
        )
        migration.upgrade()
        sql = "SELECT * from yawn_core_agentrelation ORDER BY id"
        assert db.exec_driver_sql(sql).all() == [(1, 1, 10, 20, "同学", 0)]
        db.exec_driver_sql(
            "INSERT INTO yawn_core_agentrelation VALUES(2,1,10,20,'同学',-4)"
        )
        with pytest.raises(RuntimeError, match="不能直接回退"):
            migration.downgrade()
        db.exec_driver_sql("DELETE FROM yawn_core_agentrelation WHERE id=2")
        migration.downgrade()
        assert db.exec_driver_sql(sql).all() == [(1, 1, 10, 20, "同学")]
    engine.dispose()


@pytest.mark.asyncio
async def test_registered_profile_relation_and_bond_share_core_scoped_to_receiver(  # noqa: C901, PLR0915
    capture_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import retention
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.capture import (
        capture_telegram_group_message,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.memory import _profile
    from src.plugins.yawn_core.yawn_agent.group import (
        dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.memory import compaction as memory
    from src.plugins.yawn_core.yawn_agent.memory.bot_bond import store_moment
    from src.plugins.yawn_core.yawn_agent.memory.scope import (
        TelegramMemoryReceiver,
    )

    _, db, models, grant = capture_db
    adapter_type, bot = _bot()
    adapter = bot.adapter
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())
    monkeypatch.setattr(adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(adapter, "_group_memory_compaction", True)
    monkeypatch.setattr(
        adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setattr(retention, "get_bots", lambda: {bot.self_id: bot})
    for flag in ("TELEGRAM_GROUP_AGENT_DIALOGUE", "TELEGRAM_GROUP_AGENT_PROFILE_TOOLS"):
        monkeypatch.setenv(flag, "1")
    monkeypatch.delenv("TELEGRAM_GROUP_AGENT_READ_TOOLS", raising=False)

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    gone: set[int] = set()
    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)

    async def request(req: Request) -> Response:
        action = req.url.path.rsplit("/", 1)[-1]
        assert int((req.json or {})["chat_id"]) == GROUP_ID
        if action == "getChatMember":
            user = int((req.json or {})["user_id"])
            assert user in {TELEGRAM_ID, PEER}
            data = _get_member_payload("left" if user in gone else "member", user)
        else:
            assert action == "sendMessage"
            data = _group_update("测试回复")["message"]
        return Response(200, content=json.dumps({"ok": True, "result": data}))

    monkeypatch.setattr(adapter_type, "request", request_adapter(request))
    profile = models["AgentMemory"]
    relation = models["AgentRelation"]
    own, other = (
        TelegramMemoryReceiver(-8, -4, 600, GROUP_ID),
        TelegramMemoryReceiver(-8, -9, 601, GROUP_ID),
    )
    # Same key in a QQ room, legacy untagged TG row, another Bot, and a private fact.
    for group, subject, scope, visibility, seen in (
        (GROUP_ID, TELEGRAM_ID, "group", "group", "QQ-only"),
        (-8, -5, "group", "group", "untagged"),
        (-8, -5, other.memory_scope, "telegram_group", "other-bot"),
        (-8, -5, own.memory_scope, "private", "private"),
    ):
        db.add(
            profile(
                group_id=group,
                subject_user_id=subject,
                scope=scope,
                visibility=visibility,
                memory_type="profile",
                memory_key="secret",
                content=seen,
                related_user_ids=[subject],
            )
        )
    for receiver, kind in ((0, "旧数据"), (-9, "另一台")):
        db.add(
            relation(
                receiver_bot_id=receiver,
                group_id=-8,
                subject_user_id=-5,
                object_user_id=-3,
                relation_type=kind,
                note="hidden",
            )
        )
    await db.commit()

    # An authenticated native mention really feeds familiarity and a self-reported
    # name through the original QQ compactor, without a model or real Telegram.
    raw = _group_update("@YawnBot 叫我小竹")
    raw["message"]["entities"] = [
        {"type": "mention", "offset": 0, "length": len("@YawnBot")}
    ]
    assert (
        await capture_telegram_group_message(
            db,
            Event.parse_event(raw),
            bot_id=600,
            grant=replace(grant, bot_username="YawnBot"),
        )
        == "stored"
    )
    assert await memory.compact_group_memory(db, -8) == 1

    assert (
        await _profile(db, -8, -5, "", bot=bot, chat_id=GROUP_ID)
        == "- display_name: 小竹"
    )
    # Similar moments from distinct receivers are not deduplicated into each other.
    now = memory.now_beijing()
    for receiver in (other, own):
        result = await store_moment(
            db,
            group_id=-8,
            bot_id=receiver.bot_id,
            user_id=-5,
            content="一起读书",
            evidence=[1],
            now=now,
            receiver=receiver,
        )
        assert result and result.scope == receiver.memory_scope
        await db.commit()
    db.add(
        profile(
            group_id=-8,
            subject_user_id=-5,
            scope=other.memory_scope,
            visibility="telegram_group",
            memory_type="bond",
            memory_key="foreign",
            content="hidden",
            related_user_ids=[-5],
        )
    )
    await db.commit()
    initial: list[str] = []
    proposals: list[tuple[str, dict[str, Any]]] = []
    results: list[dict[str, Any]] = []

    async def complete(
        messages: Any, tools: Any, **_kw: Any
    ) -> LLMToolCompletionResult:
        previous = [
            json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"
        ]
        if previous:
            results.extend(previous)
            response = ChatCompletionMessage(role="assistant", content="已处理")
        else:
            initial.append(str(messages))
            assert {
                "get_person_profile",
                "get_my_relationship",
                "list_user_relations",
            } <= {tool["function"]["name"] for tool in tools}
            if proposals[-1][0] == "record_user_relation":
                schema = next(
                    tool["function"]["parameters"]["properties"]
                    for tool in tools
                    if tool["function"]["name"] == "record_user_relation"
                )
                assert schema["subject_user_id"]["enum"] == [TELEGRAM_ID]
                assert "师徒" in schema["type"]["enum"]
                assert "当前发言人" in schema["type"]["description"]
            response = _proposal(_call("case", *proposals[-1]))
        return LLMToolCompletionResult(
            response, "stop", None, None, None, None, "ok", 0
        )

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)

    async def ask(
        name: str, args: dict[str, Any], text: str = "读本群资料"
    ) -> dict[str, Any]:
        raw = _group_update(f"小助手，{text}")
        raw["message"]["message_id"] = 30 + len(proposals)
        reply = _group_update("上一条消息")["message"]
        reply["from"]["id"] = PEER
        raw["message"]["reply_to_message"] = reply
        proposals.append((name, args))
        before = len(results)
        await bot.handle_event(Event.parse_event(raw))
        assert len(results) == before + 1
        return results[-1]

    assert [
        item["content"]
        for item in (await ask("get_person_profile", {"user_id": TELEGRAM_ID}))[
            "result"
        ]
    ] == ["小竹"]
    assert "一起读书" not in initial[-1]
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_CONTEXT", "1")
    bond = (await ask("get_my_relationship", {}))["result"]
    assert all(term in initial[-1] for term in ("小竹", "一起读书", "my_place"))
    assert "hidden" not in initial[-1]
    monkeypatch.delenv("TELEGRAM_GROUP_AGENT_CONTEXT")
    assert (
        bond["known"] and bond["user_id"] == TELEGRAM_ID and bond["interactions"] == 1
    )
    assert (await ask("get_my_relationship", {"user_id": PEER}))[
        "error_code"
    ] == "permission"
    assert [moment["content"] for moment in bond["shared_moments"]] == ["一起读书"]
    edge = {"subject_user_id": TELEGRAM_ID, "object_user_id": PEER, "type": "同学"}
    assert (await ask("record_user_relation", edge, "他说「记住我和对方是同学」"))[
        "error_code"
    ] == "permission"
    assert (await ask("record_user_relation", edge, "记住我和对方是同学"))["result"][
        "created"
    ]
    rows = (await ask("list_user_relations", {"user_id": TELEGRAM_ID}))["result"]
    assert [(r["subject_user_id"], r["object_user_id"], r["type"]) for r in rows] == [
        (TELEGRAM_ID, PEER, "同学")
    ]
    stored = await db.scalar(
        select(relation).where(relation.receiver_bot_id == own.bot_id)
    )
    assert stored.source_kind == "agent"
    detail = "记住我和对方是同学，备注：一起上课"
    assert (await ask("record_user_relation", {**edge, "note": "猜的"}, detail)).get(
        "error_code"
    )
    assert (await ask("record_user_relation", {**edge, "note": "一起上课"}, detail))[
        "result"
    ]["note"] == "一起上课"
    assert (await ask("list_user_relations", {"user_id": TELEGRAM_ID}))["result"][0][
        "note"
    ] == "一起上课"
    stored.source_kind = "manual"
    await db.commit()
    assert (await ask("record_user_relation", edge, "记住我和对方是同学"))[
        "error_code"
    ] == "permission"
    mentorship = {**edge, "type": "师徒"}
    assert (await ask("record_user_relation", mentorship, "记住我和对方是师徒"))[
        "error_code"
    ] == "permission"
    assert (await ask("record_user_relation", mentorship, "记住对方是我的师父"))[
        "result"
    ]["created"]
    rows = (await ask("list_user_relations", {"user_id": TELEGRAM_ID}))["result"]
    assert [
        (r["subject_user_id"], r["object_user_id"]) for r in rows if r["type"] == "师徒"
    ] == [(PEER, TELEGRAM_ID)]
    fact = {"key": "hobby", "content": "钓鱼"}
    assert (await ask("remember_about_me", fact, "本群记住我的爱好：读书")).get(
        "error_code"
    )
    fact["content"] = "读书"
    assert (await ask("remember_about_me", fact, "本群记住我的爱好：读书"))["result"][
        "created"
    ]
    stored_fact = await db.scalar(
        select(profile).where(
            profile.scope == own.memory_scope,
            profile.memory_key == "hobby",
        )
    )
    assert stored_fact and stored_fact.content == "读书"
    db.add(
        profile(
            group_id=-8,
            subject_user_id=-5,
            scope=other.memory_scope,
            visibility="telegram_group",
            memory_type="profile",
            memory_key="hobby",
            content="读书",
            related_user_ids=[-5],
        )
    )
    await db.commit()
    assert (
        await ask(
            "forget_about_me",
            {"key": "hobby", "keyword": "读书"},
            "本群删除我的爱好：读书",
        )
    )["result"]["removed"] == ["hobby"]
    assert await db.scalar(
        select(profile.id).where(
            profile.scope == other.memory_scope,
            profile.memory_key == "hobby",
        )
    )
    await _assert_scoped_profile_clear(ask, db, profile, own, other)
    raw = _group_update("@YawnBot 叫我小竹")
    raw["message"]["entities"] = [
        {"type": "mention", "offset": 0, "length": len("@YawnBot")}
    ]
    raw["message"]["message_id"] = 230
    assert (
        await capture_telegram_group_message(
            db,
            Event.parse_event(raw),
            bot_id=600,
            grant=replace(grant, bot_username="YawnBot"),
        )
        == "stored"
    )
    assert await memory.compact_group_memory(db, -8) == 1
    facts = (await ask("get_person_profile", {"user_id": TELEGRAM_ID}))["result"]
    assert [fact["key"] for fact in facts] == ["skill"]
    from src.plugins.yawn_core.yawn_agent.memory.filters import load_filters
    from src.plugins.yawn_core.yawn_agent.memory.link import suppressed

    now = memory.now_beijing()
    state = (await load_filters(db, own, {-5}, now))[-5]
    assert suppressed(
        -5, "display_name", "小竹", now=now, group_id=-8, scope="group", state=state
    )
    assert not await load_filters(db, other, {-5}, now)
    assert (
        await ask(
            "remember_about_me",
            {"key": "display_name", "content": "新名字"},
            "本群记住我的昵称：新名字",
        )
    )["result"]["created"]
    state = (await load_filters(db, own, {-5}, now))[-5]
    assert not suppressed(
        -5, "display_name", "新名字", now=now, group_id=-8, scope="group", state=state
    )
    await _assert_bond_write_and_delete(ask, db, profile, own, other)
    gone.add(PEER)
    assert (await ask("list_user_relations", {"user_id": TELEGRAM_ID}))["result"] == []
    gone.clear()
    db.add(models["AgentPrivacy"](group_id=-8, user_id=-3, opted_out=True))
    await db.commit()
    assert (await ask("get_person_profile", {"user_id": PEER}))[
        "error_code"
    ] == "permission"
    assert (await ask("list_user_relations", {"user_id": TELEGRAM_ID}))["result"] == []


async def _assert_scoped_profile_clear(
    ask: Any, db: Any, profile: Any, own: Any, other: Any
) -> None:
    db.add(
        profile(
            group_id=-8,
            subject_user_id=-5,
            scope=own.memory_scope,
            visibility="telegram_group",
            memory_type="core",
            memory_key="skill",
            source_kind="manual",
            content="管理员维护",
            related_user_ids=[-5],
        )
    )
    await db.commit()
    assert (await ask("forget_about_me", {}, "他说本群删除我的全部画像")).get(
        "error_code"
    )
    assert (
        await ask("forget_about_me", {"everywhere": True}, "本群删除我的全部画像")
    ).get("error_code")
    assert (
        await ask(
            "remember_about_me",
            {"key": "hobby", "content": "棋类"},
            "本群记住我的爱好：棋类",
        )
    )["result"]["created"]
    deleted = (await ask("forget_about_me", {}, "本群删除我的全部画像"))["result"]
    assert {"display_name", "hobby"} <= set(deleted["removed"])
    assert deleted["protected"] == ["skill"]
    assert await db.scalar(
        select(profile.id).where(
            profile.scope == other.memory_scope, profile.memory_key == "hobby"
        )
    )
    assert (await ask("get_my_relationship", {}))["result"]["known"]


async def _assert_bond_write_and_delete(
    ask: Any, db: Any, profile: Any, own: Any, other: Any
) -> None:
    from src.plugins.yawn_core.yawn_agent.memory.bot_bond import new_bond

    db.add(new_bond(own.group_id, other.bot_id, -5))
    db.add(
        profile(
            group_id=own.group_id,
            subject_user_id=-5,
            scope=own.memory_scope,
            visibility="telegram_group",
            memory_type="bond",
            memory_key="manual",
            content="管理员补记的共同经历",
            source_kind="manual",
            related_user_ids=[-5],
        )
    )
    await db.commit()
    note = {"kind": "moment", "content": "一起练习围棋"}
    message = "本群记住我们的共同经历：一起练习围棋"
    assert (await ask("note_our_bond", note, f"别人说「{message}」"))[
        "error_code"
    ] == "permission"
    assert (await ask("note_our_bond", note, message))["result"]["created"]
    assert note["content"] in [
        row["content"]
        for row in (await ask("get_my_relationship", {}))["result"]["shared_moments"]
    ]
    nickname = {"kind": "bot_calls_member", "content": "小棋手"}
    assert (await ask("note_our_bond", nickname, "本群记住你对我的称呼：小棋手"))[
        "result"
    ]["content"] == "小棋手"
    assert (await ask("get_my_relationship", {}))["result"][
        "bot_calls_member"
    ] == "小棋手"
    result = (
        await ask("forget_about_me", {"key": "bot_bond"}, "本群删除我和你的关系")
    )["result"]
    assert result["removed"] == ["bot_bond"]
    assert not (await ask("get_my_relationship", {}))["result"]["known"]
    kept = (
        await db.scalars(
            select(profile.memory_key).where(profile.memory_type == "bond")
        )
    ).all()
    assert set(kept) >= {"foreign", "manual"}
    from src.plugins.yawn_core.data_models.agent_bot_bond import AgentBotBond

    assert (await db.scalars(select(AgentBotBond.bot_id))).all() == [other.bot_id]
