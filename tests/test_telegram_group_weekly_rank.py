"""Telegram weekly public rank: mock the transport and use a synthetic scoped ledger."""

import importlib
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from test_telegram_group_transport import GROUP_ID, TELEGRAM_ID, core, group_harness

__all__ = ["core", "group_harness"]


@pytest.mark.asyncio
async def test_weekly_rank_uses_only_public_gains_from_this_telegram_group(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    models, factory, ask, role, _ = group_harness
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    def private_access(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("weekly group rank accessed private affinity storage")

    monkeypatch.setattr(plugin.store, "load", private_access)
    monkeypatch.setattr(plugin.store, "update", private_access)
    assert not await ask("/好感周榜@OtherBot")
    assert not await ask("/好感周榜", anonymous=True)
    assert "还没有" in await ask("/好感周榜")
    assert await ask("/我的好感") == await ask("/好感")
    user, group, member, event, gift = (
        models[k]
        for k in (
            "BotUser",
            "BotGroup",
            "UserGroup",
            "AffinityEvent",
            "GroupGiftReceipt",
        )
    )
    today = datetime.now(plugin.CHECKIN_TIMEZONE).date()
    monday = today - timedelta(days=today.weekday())
    old, future = monday - timedelta(days=1), today + timedelta(days=1)
    other, inactive = -663, -664
    async with factory.begin() as db:
        owner = (
            await db.scalars(select(user).where(user.platform == "telegram"))
        ).one()
        uid = owner.user_id
        gid = await db.scalar(
            select(group.group_id).where(group.platform == "telegram")
        )
        own_member = await db.get(member, (gid, uid))
        own_member.group_nickname = "本群\n名片"
        own_member.group_affinity = 8
        db.add_all(
            [
                user(user_id=TELEGRAM_ID),
                user(user_id=inactive, platform="telegram", platform_id="998844"),
                group(group_id=other, platform="telegram", platform_id="-998877"),
                group(group_id=GROUP_ID),
            ]
        )
        await db.flush()
        db.add_all(
            [
                member(
                    group_id=other,
                    user_id=uid,
                    group_nickname="跨群",
                    group_affinity=90,
                ),
                member(
                    group_id=GROUP_ID,
                    user_id=uid,
                    group_nickname="QQ 群",
                    group_affinity=91,
                ),
                member(group_id=gid, user_id=inactive, is_active=False),
                member(group_id=gid, user_id=TELEGRAM_ID, group_nickname="伪造 QQ"),
            ]
        )
        await db.flush()
        for g, u, source, day, delta in (
            (gid, uid, "checkin", monday, 7),
            (gid, uid, "milestone", today, 3),
            (gid, uid, "private_chat", today, 900),
            (gid, uid, "group_chat", today, 901),
            (gid, uid, "checkin", old, 902),
            (gid, uid, "checkin", future, 903),
            (gid, uid, "manual", today, 904),
            (gid, uid, "checkin", today, -30),
            (None, uid, "checkin", today, 905),
            (other, uid, "checkin", today, 906),
            (gid, inactive, "checkin", today, 907),
            (gid, TELEGRAM_ID, "checkin", today, 908),
            (GROUP_ID, uid, "checkin", today, 909),
        ):
            db.add(
                event(
                    group_id=g,
                    user_id=u,
                    source=source,
                    day=day,
                    delta=delta,
                    balance_after=9999,
                    note="not public",
                )
            )
        for msg, g, u, day, amount, gain in (
            (1, gid, uid, today, 1, 4),
            (2, gid, uid, today, 0, 600),
            (3, gid, uid, old, 1, 601),
            (4, gid, uid, future, 1, 602),
            (5, other, uid, today, 1, 603),
        ):
            db.add(
                gift(
                    group_id=g,
                    user_id=u,
                    message_id=msg,
                    day=day,
                    gift_key="candy",
                    quantity=amount,
                    cost=1,
                    gain=gain,
                )
            )

    async with factory() as db:
        text = await plugin.weekly_group_affinity(db, gid, today)
        assert text.splitlines() == [
            "本群好感周榜（北京时间，签到及群内送礼）",
            "1. 本群 名片 · +14 点",
        ]
        assert "还没有" in await plugin.weekly_group_affinity(db, GROUP_ID, today)
        assert (await plugin.total_group_affinity(db, gid)).splitlines() == [
            "本群好感榜",
            "1. 本群 名片 · 8 点",
        ]
        assert "还没有" in await plugin.total_group_affinity(db, GROUP_ID)
    assert (await ask("/好感榜")).splitlines() == ["本群好感榜", "1. Alice · 8 点"]
    # Presence refreshes the sender's group card from this update before replying.
    assert (await ask("/好感周榜 另一群")).splitlines() == [
        "本群好感周榜（北京时间，签到及群内送礼）",
        "1. Alice · +14 点",
    ]
    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/好感周榜")
    assert "未开启" in await ask("/好感榜")
