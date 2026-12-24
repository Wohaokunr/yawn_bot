"""Exercise the real QQ/TG raw-store boundary against the same isolated SQLite DB."""

from __future__ import annotations

import asyncio
import importlib
import json
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from nonebot import message as nb_message
from nonebot.drivers import Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_telegram_group_transport import (
    GROUP_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_transport import PKG, TELEGRAM_ID, _update, request_adapter
from test_telegram_private_transport import core as core  # noqa: PLC0414

_MEMBER_KEY = -3
_FORWARD_ID = 12

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from src.yawn_telegram_adapter import Adapter


@pytest_asyncio.fixture
async def capture_db(core: Any) -> AsyncIterator[Any]:  # noqa: ARG001
    module = importlib.import_module(PKG + "yawn_agent.adapters.telegram.group.capture")
    ingress = importlib.import_module("src.yawn_telegram_media_update")
    models = {
        name: getattr(importlib.import_module(PKG + "data_models." + path), name)
        for path, name in (
            ("bot_user", "BotUser"),
            ("bot_group", "BotGroup"),
            ("user_group", "UserGroup"),
            ("group_agent_config", "GroupAgentConfig"),
            ("agent_audit", "AgentAudit"),
            ("agent_bot_bond", "AgentBotBond"),
            ("agent_memory", "AgentMemory"),
            ("agent_memory", "AgentPrivacy"),
            ("agent_memory", "AgentRelation"),
            ("group_feature", "GroupFeature"),
            ("user_feature", "UserFeature"),
            ("group_agent_message", "GroupAgentMessage"),
        )
    }
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: models["BotGroup"].metadata.create_all(
                    db, tables=[m.__table__ for m in models.values()]
                )
            )
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            make_group, make_user = models["BotGroup"], models["BotUser"]
            session.add_all(
                [
                    make_group(
                        group_id=-8, platform="telegram", platform_id=str(GROUP_ID)
                    ),
                    make_group(group_id=GROUP_ID),
                    make_user(user_id=TELEGRAM_ID),
                    make_user(
                        user_id=-5, platform="telegram", platform_id=str(TELEGRAM_ID)
                    ),
                    make_user(user_id=-4, platform="telegram", platform_id="600"),
                    make_user(user_id=-3, platform="telegram", platform_id="301"),
                    models["UserGroup"](group_id=-8, user_id=-5),
                    models["UserGroup"](group_id=-8, user_id=-3),
                    models["GroupAgentConfig"](group_id=-8, raw_retention_days=4),
                    models["GroupFeature"](
                        group_id=-8, feature="group_agent", enabled=True
                    ),
                ]
            )
            await session.commit()
            grant = module.GroupCaptureGrant(
                600, GROUP_ID, bot_is_admin=True, privacy_disabled=True
            )

            async def capture(
                update: dict[str, Any], authorization: Any = grant
            ) -> str:
                return await module.capture_telegram_group_message(
                    session,
                    ingress.parse_media_update(deepcopy(update)),
                    bot_id=600,
                    grant=authorization,
                )

            yield capture, session, models, grant
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_store_is_shared_but_capture_is_never_implicit(
    capture_db: Any,
) -> None:
    capture, db, models, grant = capture_db
    update = _group_update("ordinary group message")
    for authorization in (
        None,
        replace(grant, bot_id=601),
        replace(grant, chat_id=GROUP_ID - 1),
        replace(grant, bot_is_admin=False),
        replace(grant, privacy_disabled=False),
    ):
        assert await capture(update, authorization) == "skipped"
    assert await capture(update) == "stored"
    assert await capture(update) == "duplicate"
    row = (await db.scalars(select(models["GroupAgentMessage"]))).one()
    assert (row.bot_id, row.group_id, row.user_id) == (-4, -8, -5)
    assert row.normalized_text == "ordinary group message"
    assert (row.expires_at - row.received_at).days == 4  # noqa: PLR2004
    assert (await db.get(models["BotGroup"], GROUP_ID)).last_active_at is None
    assert (await db.get(models["BotGroup"], -8)).last_active_at == row.received_at


@pytest.mark.asyncio
async def test_switches_member_mapping_and_opt_out_fail_closed(capture_db: Any) -> None:
    capture, db, models, _ = capture_db
    update = _group_update("not collected")
    privacy = models["AgentPrivacy"](group_id=-8, user_id=-5, opted_out=True)
    db.add(privacy)
    await db.commit()
    assert await capture(update) == "skipped"
    privacy.opted_out = False
    config = await db.get(models["GroupAgentConfig"], -8)
    config.enabled = False
    await db.commit()
    assert await capture(update) == "skipped"
    config.enabled = True
    override = models["UserFeature"](
        group_id=-8, user_id=-5, feature="group_agent", enabled=True
    )
    feature = await db.get(models["GroupFeature"], (-8, "group_agent"))
    feature.enabled = False
    db.add(override)
    await db.commit()
    assert await capture(update) == "skipped"
    feature.enabled, override.enabled = True, False
    await db.commit()
    assert await capture(update) == "skipped"
    override.enabled = True
    await db.commit()
    unknown = _group_update("unknown")
    unknown["message"]["from"]["id"] = 9999
    assert await capture(unknown) == "skipped"
    (await db.get(models["UserGroup"], (-8, -5))).is_active = False
    await db.commit()
    assert await capture(update) == "skipped"
    assert not (await db.scalars(select(models["GroupAgentMessage"]))).all()


@pytest.mark.asyncio
async def test_metadata_only_never_copies_quotes_or_third_party_forwards(
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, db, models, _ = capture_db
    qq = importlib.import_module(PKG + "yawn_agent.adapters.qq.agent")
    download = AsyncMock(side_effect=AssertionError("unexpected QQ media resolution"))
    monkeypatch.setattr(qq, "prepare_media_inputs", download)
    doc = _group_update("")
    del doc["message"]["text"]
    doc["message"].update(
        caption="see Ada",
        caption_entities=[
            {
                "type": "text_mention",
                "offset": 4,
                "length": 3,
                "user": {"id": 301, "first_name": "Ada", "is_bot": False},
            }
        ],
        document={
            "file_id": "opaque-file",
            "file_unique_id": "unique",
            "file_size": 42,
            "file_name": "plan.txt",
        },
        reply_to_message=dict(
            _group_update("never copy this quoted body")["message"],
            message_id=8,
        ),
    )
    assert await capture(doc) == "stored"
    row = (await db.scalars(select(models["GroupAgentMessage"]))).one()
    assert row.reply_chain == [{"message_id": 8, "user_id": -5}]
    assert row.media_refs == [
        {
            "type": "document",
            "platform": "telegram",
            "file_id": "opaque-file",
            "size_bytes": 42,
            "file_name": "plan.txt",
        }
    ]
    assert any(s["data"].get("user_id") == _MEMBER_KEY for s in row.segments)
    assert "Ada" not in row.normalized_text
    assert await capture(doc) == "duplicate"
    relation = (await db.scalars(select(models["AgentRelation"]))).one()
    assert (
        relation.group_id,
        relation.subject_user_id,
        relation.object_user_id,
        relation.relation_type,
        relation.evidence_count,
    ) == (-8, -5, _MEMBER_KEY, "mentions", 1)
    other = _group_update("never copy forwarded content")
    other["message"].update(
        message_id=_FORWARD_ID,
        forward_origin={
            "type": "user",
            "date": 1,
            "sender_user": {"id": 301, "is_bot": False, "first_name": "Ada"},
        },
    )
    assert await capture(other) == "stored"
    forward = (
        await db.scalars(
            select(models["GroupAgentMessage"]).where(
                models["GroupAgentMessage"].message_id == _FORWARD_ID
            )
        )
    ).one()
    assert forward.forward_tree and forward.normalized_text == "[转发]"
    assert forward.forward_tree[0]["user_id"] == _MEMBER_KEY
    db.add(models["AgentPrivacy"](group_id=-8, user_id=_MEMBER_KEY, opted_out=True))
    await db.commit()
    other["message"]["message_id"] += 1
    assert await capture(other) == "stored"
    protected = (
        await db.scalars(
            select(models["GroupAgentMessage"]).where(
                models["GroupAgentMessage"].message_id == other["message"]["message_id"]
            )
        )
    ).one()
    assert protected.forward_tree[0]["user_id"] is None
    doc["message"]["message_id"] += 10
    assert await capture(doc) == "stored"
    protected = (
        await db.scalars(
            select(models["GroupAgentMessage"]).where(
                models["GroupAgentMessage"].message_id == doc["message"]["message_id"]
            )
        )
    ).one()
    assert not any(s["data"].get("user_id") for s in protected.segments)
    download.assert_not_awaited()


@pytest.mark.asyncio
async def test_qq_entry_still_ingests_media_and_keeps_native_ids(
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, db, models, _ = capture_db
    qq = importlib.import_module(PKG + "yawn_agent.adapters.qq.agent")
    parser = importlib.import_module(PKG + "yawn_agent.adapters.qq.message_parser")
    prepare = AsyncMock(return_value=([], [], []))
    monkeypatch.setattr(qq, "prepare_media_inputs", prepare)
    monkeypatch.setattr(qq, "schedule_auto_caption", lambda *_: None)
    payload = parser.NormalizedMessage(
        "hello", [], media_refs=[{"type": "image", "url": "local"}]
    )
    event = SimpleNamespace(
        group_id=GROUP_ID,
        message_id=-300,
        get_user_id=lambda: str(TELEGRAM_ID),
        sender=SimpleNamespace(
            card="QQ card", nickname="nick", role="admin", title="title"
        ),
    )
    await qq._persist_message(SimpleNamespace(self_id="600"), event, payload, db)
    prepare.assert_awaited_once()
    assert await capture(_group_update("Telegram")) == "stored"
    rows = (
        await db.scalars(
            select(models["GroupAgentMessage"]).order_by(models["GroupAgentMessage"].id)
        )
    ).all()
    assert len(rows) == 2  # noqa: PLR2004
    qq_row, telegram_row = rows
    assert (qq_row.user_id, qq_row.group_id, qq_row.bot_id, qq_row.message_id) == (
        TELEGRAM_ID,
        GROUP_ID,
        600,
        -300,
    )
    assert (qq_row.sender_name, qq_row.role, qq_row.title) == (
        "QQ card",
        "admin",
        "title",
    )
    assert qq_row.media_refs == [{"type": "image"}]
    assert (telegram_row.user_id, telegram_row.group_id, telegram_row.bot_id) == (
        -5,
        -8,
        -4,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("multi", [False, True])
async def test_real_group_ingress_only_stores_after_exact_startup_check(  # noqa: PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, *, multi: bool
) -> None:
    _, db, models, _ = capture_db
    orm = importlib.import_module("nonebot_plugin_orm")
    adapter_mod = importlib.import_module("src.yawn_telegram_adapter")
    core_private = importlib.import_module(PKG + "telegram_private")
    monkeypatch.setattr(
        nb_message,
        "_event_preprocessors",
        {
            dep
            for dep in nb_message._event_preprocessors
            if dep.call is core_private.telegram_private_only
        },
    )
    requests = []
    diagnostic_group = GROUP_ID - 1
    companion_group_key = -18
    if multi:
        db.add(
            models["BotGroup"](
                group_id=companion_group_key,
                platform="telegram",
                platform_id=str(diagnostic_group),
            )
        )
        await db.flush()
        db.add_all(
            [
                models["UserGroup"](group_id=companion_group_key, user_id=-5),
                models["GroupAgentConfig"](group_id=companion_group_key),
                models["GroupFeature"](
                    group_id=companion_group_key, feature="group_agent", enabled=True
                ),
            ]
        )
        await db.commit()

    async def request(setup: Request) -> Response:
        method = setup.url.path.rsplit("/", 1)[-1]
        requests.append(method)
        if method == "getMe":
            value = {
                "id": 600,
                "first_name": "Bot",
                "is_bot": True,
                "can_read_all_group_messages": True,
            }
        elif method == "getChatMember":
            assert setup.json and setup.json["user_id"] == "600"
            room = int(setup.json["chat_id"])
            assert room in {GROUP_ID, diagnostic_group}
            role = "creator" if room == GROUP_ID or multi else "member"
            value = _get_member_payload(role, 600)
        else:
            raise AssertionError(method)
        return Response(200, content=json.dumps({"result": value}))

    repo_factory = async_sessionmaker(db.bind, expire_on_commit=False)
    opens = 0

    def session() -> Any:
        nonlocal opens
        opens += 1
        return repo_factory()

    monkeypatch.setattr(orm, "get_session", session)
    monkeypatch.setattr(adapter_mod.Adapter, "request", request_adapter(request))
    groups = f"{GROUP_ID},{diagnostic_group}"
    monkeypatch.setenv("TELEGRAM_SELF_CHECK_GROUP_IDS", groups)
    monkeypatch.delenv("TELEGRAM_GROUP_CAPTURE_TARGET", raising=False)
    _, disabled = _bot()
    disabled_adapter = cast("Adapter", disabled.adapter)
    await disabled_adapter._Adapter__handle_update(disabled, _group_update("no opt in"))
    assert opens == 0
    configured = f"600:{GROUP_ID}"
    if multi:
        configured += f",600:{diagnostic_group}"
    monkeypatch.setenv("TELEGRAM_GROUP_CAPTURE_TARGET", configured)
    _, bot = _bot()
    adapter = cast("Adapter", bot.adapter)
    await adapter._Adapter__handle_update(bot, _group_update("not checked"))
    assert opens == 0
    await bot.get_me()
    await asyncio.wait_for(adapter._startup_check_tasks[bot.self_id], timeout=3)
    assert adapter.startup_self_check(bot.self_id) == (
        "disabled",
        "admin" if multi else "not_admin",
    )
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    assert adapter.allows_group_dialogue(bot, GROUP_ID)
    assert adapter.allows_group_dialogue(bot, diagnostic_group) is multi
    assert adapter.current_group_agent_target(bot) == (None if multi else GROUP_ID)
    wake = importlib.import_module(
        PKG + "yawn_agent.adapters.telegram.group.schedule_wake"
    )
    monkeypatch.setattr(wake, "get_bots", lambda: {bot.self_id: bot})
    monkeypatch.setenv(wake.TELEGRAM_GROUP_SCHEDULE_SWITCH, "1")
    primary_wake = wake.TelegramWakeRoute(bot, adapter, GROUP_ID, TELEGRAM_ID)
    companion_wake = wake.TelegramWakeRoute(bot, adapter, diagnostic_group, TELEGRAM_ID)
    assert primary_wake.is_current()
    assert companion_wake.is_current() is multi
    another = _group_update("wrong group")
    another["message"]["chat"]["id"] -= 2
    await adapter._Adapter__handle_update(bot, another)
    assert opens == 0
    await adapter._Adapter__handle_update(bot, _group_update("a normal group message"))
    photo = _update(None, chat_type="supergroup")
    photo["message"]["message_id"] += 10
    photo_size = 123
    photo["message"]["photo"][0]["file_size"] = photo_size
    await adapter._Adapter__handle_update(bot, photo)
    assert opens == 2  # noqa: PLR2004
    rows = (
        await db.scalars(
            select(models["GroupAgentMessage"]).order_by(models["GroupAgentMessage"].id)
        )
    ).all()
    assert [row.group_id for row in rows] == [-8, -8]
    assert rows[0].normalized_text == "a normal group message"
    assert rows[1].media_refs[0]["file_id"] == "synthetic-photo"
    assert rows[1].media_refs[0]["size_bytes"] == photo_size
    admin_changed = {
        "update_id": 2,
        "my_chat_member": {
            "chat": {"id": GROUP_ID, "type": "supergroup"},
            "from": {"id": 300, "first_name": "Owner", "is_bot": False},
            "date": 1,
            "old_chat_member": _get_member_payload("creator", 600),
            "new_chat_member": _get_member_payload("member", 600),
        },
    }
    await adapter._Adapter__handle_update(bot, admin_changed)
    await adapter._Adapter__handle_update(bot, _group_update("no longer authorized"))
    assert opens == len(rows)
    assert not adapter.allows_group_dialogue(bot, GROUP_ID)
    assert not primary_wake.is_current()
    if multi:
        assert adapter.allows_group_dialogue(bot, diagnostic_group)
        assert companion_wake.is_current()
        assert adapter.current_group_agent_target(bot) is None
        companion = _group_update("仍在授权的第二个群")
        companion["message"]["chat"]["id"] = diagnostic_group
        await adapter._Adapter__handle_update(bot, companion)
        assert opens == len(rows) + 1
        second = await db.scalar(
            select(models["GroupAgentMessage"]).where(
                models["GroupAgentMessage"].group_id == companion_group_key
            )
        )
        assert second and second.normalized_text == "仍在授权的第二个群"
    assert requests == ["getMe", "getChatMember", "getChatMember"]


@pytest.mark.asyncio
async def test_raw_capture_is_not_given_to_group_models_and_still_expires(
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing

    capture, db, models, _ = capture_db
    store = importlib.import_module(
        PKG + "yawn_agent.adapters.telegram.group.retention"
    )
    memory = importlib.import_module(PKG + "yawn_agent.memory.compaction")
    proactive = importlib.import_module(PKG + "yawn_agent.group.proactive")
    compact = AsyncMock(side_effect=AssertionError("raw capture entered compaction"))
    candidate = AsyncMock(side_effect=AssertionError("raw capture entered proactive"))
    monkeypatch.setattr(memory, "_compact_group_memory_locked", compact)
    monkeypatch.setattr(proactive, "latest_activity", candidate)
    assert await capture(_group_update("synthetic retained content")) == "stored"
    assert await memory.compact_group_memory_backlog(db, -8) == 0
    now = now_beijing()
    assert not await proactive._memory_due(db, -8, now, force=True)
    assert await proactive._collect_candidates(db, now) == []
    candidate.assert_not_awaited()
    (row,) = (await db.scalars(select(models["GroupAgentMessage"]))).all()
    await store.expire_telegram_group_messages(
        db, row.expires_at - timedelta(seconds=1)
    )
    assert await db.get(models["GroupAgentMessage"], row.id) is not None
    await store.expire_telegram_group_messages(
        db, row.expires_at + timedelta(seconds=1)
    )
    assert not (await db.scalars(select(models["GroupAgentMessage"]))).all()


@pytest.mark.asyncio
async def test_shared_compaction_waits_for_separate_grant_and_preserves_failed_input(  # noqa: PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, db, models, _ = capture_db
    store = importlib.import_module(
        PKG + "yawn_agent.adapters.telegram.group.retention"
    )
    memory = importlib.import_module(PKG + "yawn_agent.memory.compaction")
    proactive = importlib.import_module(PKG + "yawn_agent.group.proactive")
    model = AsyncMock(return_value=None)
    monkeypatch.setattr(memory, "_model_summary", model)
    adapter_type, fake = _bot()

    async def member_request(setup: Request) -> Response:
        assert setup.url.path.endswith("/getChatMember")
        assert setup.json is not None and int(setup.json["chat_id"]) == GROUP_ID
        result = _get_member_payload("member", TELEGRAM_ID)
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    monkeypatch.setattr(adapter_type, "request", request_adapter(member_request))
    adapter = fake.adapter
    monkeypatch.setattr(store, "get_bots", lambda: {fake.self_id: fake})
    monkeypatch.setattr(adapter, "_capture_target", (fake.self_id, GROUP_ID))
    monkeypatch.setattr(adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    for idx in range(proactive._MEMORY_TRIGGER_COUNT):
        update = _group_update("用于离线验证群消息整理流程的合成文本。" * 10)
        update["message"]["message_id"] += idx
        assert await capture(update) == "stored"

    now = memory.now_beijing()
    assert not await proactive._memory_due(db, -8, now, force=False)
    assert await memory.compact_group_memory(db, -8, now=now) == 0
    model.assert_not_awaited()

    monkeypatch.setattr(adapter, "_group_memory_compaction", True)
    assert await proactive._memory_due(db, -8, now, force=False)
    assert await memory.compact_group_memory(db, -8, now=now) == 0
    model.assert_awaited_once()
    config = await db.get(models["GroupAgentConfig"], -8)
    assert config.memory_last_error
    assert not config.last_compacted_message_id
    rows = (await db.scalars(select(models["GroupAgentMessage"]))).all()
    assert len(rows) == proactive._MEMORY_TRIGGER_COUNT

    monkeypatch.setattr(adapter, "_capture_membership_changed", True)
    assert await memory.compact_group_memory(db, -8, now=now) == 0
    model.assert_awaited_once()

    monkeypatch.setattr(adapter, "_capture_membership_changed", False)
    config.cross_group_visibility = "public_summary"
    await db.commit()
    model.return_value = {
        "summary": "成员讨论测试资料如何分类保存。",
        "public_summary": "大家讨论如何更好地整理日常研究资料。",
    }

    def revoke_during_model(*_args: Any, **_kwargs: Any) -> Any:
        monkeypatch.setattr(adapter, "_capture_membership_changed", True)
        return model.return_value

    model.side_effect = revoke_during_model
    assert await memory.compact_group_memory(db, -8, now=now) == 0
    assert not (await db.scalars(select(models["AgentMemory"]))).all()
    monkeypatch.setattr(adapter, "_capture_membership_changed", False)
    model.side_effect = None
    assert await memory.compact_group_memory(db, -8, now=now) > 0
    records = (await db.scalars(select(models["AgentMemory"]))).all()
    summaries = [row for row in records if row.memory_type == "summary"]
    assert any(row.memory_key.startswith("tg_daily:") for row in summaries)
    assert {row.visibility for row in summaries} == {"telegram_group"}
    assert {row.visibility for row in records if row.memory_type != "summary"} == {
        "internal"
    }
