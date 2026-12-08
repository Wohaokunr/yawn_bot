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
async def test_registered_relay_requires_bound_human_review(  # noqa: PLR0915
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
    roles = {
        TELEGRAM_ID: "creator",
        member: "administrator",
        600: "administrator",
        601: "administrator",
    }

    async def request(setup: Request) -> Response:
        nonlocal seq
        data = setup.json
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
    ) -> dict[str, Any] | None:
        nonlocal seq
        seq += 1
        raw = _update(text)
        raw["message"]["message_id"] = seq
        raw["message"]["chat"]["id"] = actor
        raw["message"]["from"]["id"] = actor
        if quote is not None:
            raw["message"]["reply_to_message"] = deepcopy(quote)
        before = len(updates)
        await peer.adapter._Adapter__handle_update(peer, raw)  # pyright: ignore[reportAttributeAccessIssue]
        return next(
            (message for room, message in updates[before:] if room == actor), None
        )

    proposal = "/转告到群@YawnBot 请周五带书，保留 <b> 原样。"
    confirm = "/确认转告"
    assert await say(proposal) is None  # Independent relay switch defaults off.
    monkeypatch.setenv(_FLAG, "1")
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

    preview = await say(proposal)
    assert preview is not None
    await say("/取消转告", quote=preview)
    await say(confirm, quote=preview)
    assert group_posts == [message]
    preview = await say(proposal)
    assert preview is not None
    roles[600] = "member"
    await say(confirm, quote=preview)
    assert group_posts == [message]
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
    assert group_posts == [message]
    roles[TELEGRAM_ID] = "creator"
    manage.set_policy(-8, {"allow_relay": False}, actor="fixture")
    await say(confirm, quote=preview)
    assert group_posts == [message]
    (tmp_path / "group" / "-8.json").write_text("invalid JSON", encoding="utf-8")
    rejected = await say(proposal)
    assert rejected is not None and "无法验证" in rejected["text"]
    assert group_posts == [message]
    assert not (tmp_path / "private-qq").exists()
    assert (
        await db.scalar(select(func.count()).select_from(models["GroupAgentMessage"]))
        == 0
    )
    bridge.reset_for_tests()
