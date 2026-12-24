"""Registered group routing with original QQ rules, SQLite and simulated Telegram."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from nonebot import message as nb_message
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_scoped_session
from test_telegram_group_agent_schedule import _message, capture_db, core, harness

__all__ = ["capture_db", "core", "harness"]


@pytest.mark.asyncio
async def test_group_quote_and_scoped_reward(  # noqa: C901, PLR0915
    harness: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import nonebot_plugin_orm as orm
    from test_telegram_private_shared_todo import _call, _proposal

    from src.plugins.yawn_core import affinity_economy as economy
    from src.plugins.yawn_core import group_quests as q
    from src.plugins.yawn_core import telegram_group
    from src.plugins.yawn_core.data_models.group_gift_receipt import GroupGiftReceipt
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        affinity_rewards as rewards,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.group import dialogue

    h = harness
    today = datetime(2026, 12, 3, 12, tzinfo=timezone(timedelta(hours=8)))
    conn = await h.db.connection()
    for model in (q.CheckinRecord, q.CheckinUser, q.GroupQuestClaim, GroupGiftReceipt):
        await conn.run_sync(model.__table__.create)
    member = await h.db.get(q.UserGroup, (-8, -5))
    member.group_affinity = 245
    h.db.add_all(
        [
            h.models["BotGroup"](group_id=-9, platform="telegram", platform_id="-900"),
            q.UserGroup(group_id=-9, user_id=-5),
            q.CheckinUser(group_id=-9, user_id=-5, points=10000),
            q.CheckinUser(group_id=-8, user_id=-5, points=0),
        ]
    )
    for offset in range(3):
        h.db.add(
            q.CheckinRecord(
                group_id=-8,
                user_id=-5,
                checkin_date=today.date() - timedelta(days=offset),
                reward=10,
            )
        )
    await h.db.commit()
    sessions = async_scoped_session(h.factory, scopefunc=lambda: "rewards")
    monkeypatch.setattr(orm, "_session_factory", h.factory, raising=False)
    monkeypatch.setattr(orm, "_scoped_sessions", sessions, raising=False)
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(
        nb_message,
        "_run_preprocessors",
        {
            d
            for d in nb_message._run_preprocessors
            if d.call is telegram_group.require_explicit_telegram_group_route
        },
    )
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_CHECKIN_TOOLS", "1")
    monkeypatch.setattr(rewards, "get_session", h.factory)
    monkeypatch.setattr(rewards, "now_beijing", lambda: today)
    monkeypatch.setattr(rewards, "_pending", {})

    # SQLite :memory: has just one connection. Opening another session and
    # closing it inside a nested tool would roll back the shared savepoint.
    @asynccontextmanager
    async def dialogue_session() -> AsyncIterator[Any]:
        yield h.db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", dialogue_session)
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer

    clock = 0.0

    async def advance(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    h.bot.adapter._outbound_pacers[h.bot.self_id] = TelegramOutboundPacer(
        clock=lambda: clock, sleep=advance
    )
    results: list[Any] = []
    view = "shop"
    action: dict[str, Any] = {}

    async def complete(
        messages: Any, tools: Any, **_kwargs: Any
    ) -> LLMToolCompletionResult:
        previous = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if previous:
            results.extend(previous)
            reply = ChatCompletionMessage(role="assistant", content="已查看")
        else:
            assert "my_affinity" in {t["function"]["name"] for t in tools}
            if action:
                reply = _proposal(_call("act", "affinity_action", action))
            else:
                reply = _proposal(_call("read", "my_affinity", {"view": view}))
        return LLMToolCompletionResult(reply, "stop", None, None, None, None, "ok", 0)

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)

    async def ask(text: str, **kwargs: Any) -> str:
        length = len(h.sent)
        try:
            await h.bot.handle_event(_message(text, **kwargs))
        finally:
            await sessions.remove()
        return h.sent[-1] if len(h.sent) > length else ""

    await ask("小助手，查看我的本群兑换资格")
    quote = results[-1]["result"]
    assert quote["scope"] == "当前群本人" and "尚未兑换" in quote["note"]
    expected = economy.shop_view(245, {})
    assert expected and quote["shop"] == [
        {
            "name": row["name"],
            "min_level": row["min_level"],
            "unlocked": row["unlocked"],
            "price_points": row["final_price"],
            "enough_group_points": row["final_price"] == 0,
        }
        for row in expected
    ]
    await ask("小助手，查看好感商店", mid=12)
    assert isinstance(results[-1]["result"], str)
    view = "perks"
    await ask("小助手，查看我的本群好感权益", mid=13)
    perks = results[-1]["result"]
    assert perks["perks"]["level"] == quote["level"]
    assert "to_next" not in perks.get("next_level_unlocks", {})

    view = "gifts"
    await ask("小助手，查看我的本群送礼资格", mid=14)
    gifts = results[-1]["result"]
    assert gifts["level"] == quote["level"] and gifts["gifts"]
    assert not any(item["can_send_one"] for item in gifts["gifts"])
    assert await h.db.scalar(select(GroupGiftReceipt)) is None
    await h.db.commit()
    prepare = "/好感任务 准备领取"
    confirm = "/好感任务 确认领取"
    assert "尚未达标" in await ask(prepare, uid=301)
    assert not await ask(prepare, forwarded=True)
    assert confirm in await ask(prepare)
    receipt = h.receipts[-1]
    for kwargs in ({"uid": 301}, {"author": 601}, {"mid": receipt}):
        assert "领取成功" not in await ask(confirm, receipt=receipt, **kwargs)
    assert "未发放" in await ask("/周任务 确认领取", receipt=receipt)
    with monkeypatch.context() as local:
        local.setattr(rewards, "now_beijing", lambda: today + timedelta(days=1))
        assert "未发放" in await ask(confirm, receipt=receipt)
    feature = await h.db.get(h.models["GroupFeature"], (-8, "group_agent"))
    feature.enabled = False
    await h.db.commit()
    assert not await ask(confirm, receipt=receipt)
    feature.enabled = True
    await h.db.commit()
    assert "未发放" in await ask(confirm, receipt=receipt)
    assert "2026-12-03" in await ask(prepare)
    receipt = h.receipts[-1]
    async with h.factory() as db:
        assert await db.scalar(select(q.GroupQuestClaim)) is None
    assert "领取成功：+2" in await ask(confirm, receipt=receipt)
    assert "未发放" in await ask(confirm, receipt=receipt)
    assert "已经领取" in await ask(prepare)
    assert "2026-11-30" in await ask("/周任务 准备领取")
    assert "领取成功：+5" in await ask("/周任务 确认领取", receipt=h.receipts[-1])
    async with h.factory() as db:
        assert {
            (r.group_id, r.user_id, r.quest_key)
            for r in await db.scalars(select(q.GroupQuestClaim))
        } == {(-8, -5, "daily_checkin"), (-8, -5, "weekly_checkin")}
        assert (
            await db.get(q.CheckinUser, (-8, -5))
        ).points == q.DAILY.points + q.WEEKLY.points
        assert (await db.get(q.CheckinUser, (-9, -5))).points == 10000  # noqa: PLR2004

    # All the non-private QQ views; the group never borrows the account wallet.
    for mid, (view, wording) in enumerate(
        (
            ("overview", "本群等级"),
            ("quests", "本群签到"),
            ("weekly", "本群签到"),
            ("bond", "本群签到回忆"),
            ("badges", "本群关系徽章"),
        ),
        201,
    ):
        await ask(f"小助手，查看本群 {view}", mid=mid)
        assert wording in results[-1]["result"], (view, results[-1])
    wallet = await h.db.get(q.CheckinUser, (-8, -5), populate_existing=True)
    wallet.points = 300
    await h.db.commit()
    action = {"action": "gift", "item": "糖果", "count": 2}
    await ask("小助手，送礼 糖果", mid=210)
    assert results[-1]["error_code"] == "permission"

    for mid, (action, phrase, expected_text) in enumerate(
        (
            ({"action": "gift", "item": "糖果"}, "送礼 糖果", "本群签到积分"),
            ({"action": "buy", "item": "好感护盾"}, "兑换 好感护盾", "兑换成功"),
            ({"action": "nickname", "nickname": "小南"}, "叫我 小南", "小南"),
            ({"action": "interact", "item": "击掌"}, "击掌", "不加分"),
            ({"action": "fortune"}, "今日缘分", "本群今日缘分"),
        ),
        211,
    ):
        await ask("小助手，" + phrase, mid=mid)
        assert expected_text in results[-1]["result"], (action, phrase, results[-1])
    async with h.factory() as db:
        gift_receipt = await db.get(GroupGiftReceipt, (-8, 211))
        assert gift_receipt and gift_receipt.quantity == 1
        paid = (await db.get(q.CheckinUser, (-8, -5))).points
        shield = next(row for row in expected if row["key"] == "shield")
        assert paid == 300 - gift_receipt.cost - shield["final_price"]
        assert (await db.get(q.UserGroup, (-8, -5))).group_affinity_nickname == "小南"
        assert (await db.get(q.CheckinUser, (-9, -5))).points == 10000  # noqa: PLR2004
