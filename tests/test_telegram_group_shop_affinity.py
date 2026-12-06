"""Verify group checkout pricing against the synthetic SDK and SQLite."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from test_telegram_group_transport import core, group_harness
from test_telegram_private_transport import PKG

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["core", "group_harness"]


@pytest.mark.asyncio
async def test_group_shop_prices_and_unlocks_only_use_receiving_group(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    models, factory, ask, _, _ = group_harness
    monkeypatch.setenv("AFFINITY_DATA_DIR", str(tmp_path))
    economy = importlib.import_module(PKG + "affinity_economy")
    private_affinity = AsyncMock(side_effect=AssertionError("private affinity read"))
    monkeypatch.setattr(economy, "load_points", private_affinity)
    policy = economy.load_policy().model_copy(deep=True)
    known = {label: threshold for threshold, label in economy.affinity.LEVELS}
    rank = "挚友"
    level = policy.perks(rank)
    level.shop_discount_pct = 25
    monkeypatch.setattr(economy, "load_policy", lambda: policy)

    user, group, member, points = (
        models[k] for k in ("BotUser", "BotGroup", "UserGroup", "CheckinUser")
    )
    # The real SDK event first establishes the private test DB's membership.
    menu = await ask("/好感商店")
    assert "按本群好感" in menu
    starting_points = 200
    other_gid = -999
    async with factory() as db:
        tg = await db.scalar(select(user).where(user.platform == "telegram"))
        here = await db.scalar(select(group).where(group.platform == "telegram"))
        uid, gid = tg.user_id, here.group_id
        tg.affinity = known[rank]
        db.add(group(group_id=other_gid, platform="telegram", platform_id="-444"))
        await db.flush()
        db.add(member(group_id=other_gid, user_id=uid, group_affinity=known[rank]))
        db.add_all(
            [
                points(group_id=gid, user_id=uid, points=starting_points),
                points(group_id=other_gid, user_id=uid, points=starting_points),
            ]
        )
        await db.commit()

    blocked = await ask("/兑换 好感护盾")
    assert "本群好感尚未达到" in blocked and rank not in blocked
    async with factory() as db:
        assert (await db.get(points, (gid, uid))).points == starting_points
        tg = await db.get(user, uid)
        tg.affinity = 0
        here_member = await db.get(member, (gid, uid))
        here_member.group_affinity = known[rank]
        await db.commit()

    receipt = await ask("/兑换 好感护盾")
    assert "兑换成功：好感护盾×1" in receipt and rank not in receipt
    cost = economy.price_after_discount(
        policy.item("shield").price, level.shop_discount_pct
    )
    async with factory() as db:
        assert (await db.get(points, (gid, uid))).points == starting_points - cost
        assert (await db.get(points, (other_gid, uid))).points == starting_points
        assert (await db.get(user, uid)).affinity == 0
    private_affinity.assert_not_awaited()


@pytest.mark.asyncio
async def test_group_catalog_shows_public_requirements_without_loading_inventory(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, ask, role, _ = group_harness
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")
    policy = plugin.load_policy().model_copy(deep=True)
    shield, repair = policy.item("shield"), policy.item("repair_card")
    assert shield is not None and repair is not None
    shield.min_level = "挚友"
    shield.price = 92
    repair.enabled = False
    monkeypatch.setattr(plugin, "load_policy", lambda: policy)
    monkeypatch.setattr(plugin.economy, "load_policy", lambda: policy)
    private_load = AsyncMock(side_effect=AssertionError("private affinity read"))
    monkeypatch.setattr(plugin.economy, "load_points", private_load)

    def no_inventory(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("group shop read or changed inventory")

    monkeypatch.setattr(plugin.store, "load", no_inventory)
    monkeypatch.setattr(plugin.store, "update", no_inventory)

    menu = await ask("/好感商店")
    assert "好感护盾：92 积分（基础价）｜本群好感需达「挚友」" in menu
    assert repair.name not in menu
    assert "个人折扣" not in menu and "已有" not in menu

    role["status"] = "administrator"
    assert "已关闭" in await ask("/群管理 关闭 签到")
    assert "未开启" in await ask("/好感商店")
    assert "好感护盾：92" in await ask("/好感商店", group_id=-10101)
    assert "已开启" in await ask("/群管理 开启 签到")

    for item in policy.shop:
        item.enabled = False
    assert await ask("/好感商店") == "本群好感商店暂无可兑换道具。"
    policy.enabled = False
    assert await ask("/好感商店") == "好感玩法当前未开启。"
    assert await ask("/兑换 好感护盾") == "好感玩法当前未开启，未兑换。"
    private_load.assert_not_awaited()
