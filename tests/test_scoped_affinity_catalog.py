"""The Telegram-scoped affinity tool can see policy, not account state."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from test_telegram_private_history import platform, setup

__all__ = ["platform", "setup"]


@pytest.mark.asyncio
async def test_scoped_affinity_reads_shared_policy_without_account_or_wallet(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.affinity_policy import AffinityPolicy
    from src.plugins.yawn_core.data_models.global_user_feature import GlobalUserFeature
    from src.plugins.yawn_core.yawn_agent.tools.handlers import affinity

    _, key, _ = setup
    own = key()
    session = AsyncMock()
    session.get.return_value = None
    policy = AffinityPolicy()
    shield, repair = policy.item("shield"), policy.item("repair_card")
    assert shield is not None and repair is not None
    shield.price, shield.min_level = 96, "挚友"
    repair.enabled = False
    ordinary = affinity.economy.shop_view(0, {"inventory": {"shield": 3}}, policy)
    monkeypatch.setattr(affinity, "load_policy", lambda: policy)
    for domain, name in (
        (affinity.store, "load"),
        (affinity.store, "update"),
        (affinity.perks, "load_points"),
        (affinity.economy, "wallet"),
        (affinity.economy, "buy_item"),
    ):

        def bound(*_: Any, **__: Any) -> None:
            pytest.fail("public catalog used personal data or a write path")

        monkeypatch.setattr(domain, name, bound)
    current = AsyncMock(return_value=own)

    shop = await affinity.scoped_affinity_catalog(
        session, own, {"action": "shop"}, current_scope=current
    )
    session.get.assert_awaited_once_with(
        GlobalUserFeature, {"user_id": own.actor.storage_user_id, "feature": "checkin"}
    )
    assert set(shop) == {"enabled", "shop"} and shop["enabled"]
    assert "repair_card" not in {row["key"] for row in shop["shop"]}
    common_keys = {"key", "name", "description", "price", "min_level"}
    assert shop["shop"] == [
        {field: value for field, value in row.items() if field in common_keys}
        for row in ordinary
    ]
    perks = await affinity.scoped_affinity_catalog(
        session, own, {"action": "perks"}, current_scope=current
    )
    assert set(perks) == {"enabled", "all_levels"}
    assert all(set(row) == {"level", "unlocks"} for row in perks["all_levels"])
    assert [row["level"] for row in perks["all_levels"]] == [
        row.level for row in policy.levels
    ]
    policy.enabled = False
    assert await affinity.scoped_affinity_catalog(
        session, own, {"action": "shop"}, current_scope=current
    ) == {"enabled": False, "shop": []}
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_scoped_affinity_denies_wrong_scope_feature_and_mutations(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.tools.args import (
        ERROR_INVALID_ARGS,
        ERROR_PERMISSION,
        ToolError,
    )
    from src.plugins.yawn_core.yawn_agent.tools.handlers import affinity

    _, key, _ = setup
    own = key()
    read_policy = Mock(side_effect=AssertionError("denied calls must not read policy"))
    monkeypatch.setattr(affinity, "load_policy", read_policy)
    session = AsyncMock()
    for current in (None, key(bot_id=99), key(native_id="24"), key(storage_id=-4)):
        with pytest.raises(ToolError) as denied:
            await affinity.scoped_affinity_catalog(
                session,
                own,
                {"action": "shop"},
                current_scope=AsyncMock(return_value=current),
            )
        assert denied.value.code == ERROR_PERMISSION
    session.get.assert_not_awaited()
    verified = AsyncMock(return_value=own)
    for action in (
        *affinity.AFFINITY_ACTIONS,
        "moment",
        "overview",
        "bag",
        "bond",
        "quests",
        "weekly",
    ):
        with pytest.raises(ToolError) as unsupported:
            await affinity.scoped_affinity_catalog(
                session, own, {"action": action}, current_scope=verified
            )
        assert unsupported.value.code == ERROR_INVALID_ARGS
    with pytest.raises(ToolError) as override:
        await affinity.scoped_affinity_catalog(
            session, own, {"action": "shop", "group": "23"}, current_scope=verified
        )
    assert override.value.code == ERROR_INVALID_ARGS
    verified.assert_not_awaited()

    session.get.return_value = SimpleNamespace(enabled=False)
    with pytest.raises(ToolError) as feature_off:
        await affinity.scoped_affinity_catalog(
            session, own, {"action": "shop"}, current_scope=verified
        )
    assert feature_off.value.code == ERROR_PERMISSION
    read_policy.assert_not_called()
    session.commit.assert_not_awaited()
