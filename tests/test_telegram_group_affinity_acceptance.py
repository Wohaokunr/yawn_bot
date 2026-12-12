"""Roadmap #146: no group affinity command or alias silently disappears."""

from typing import Any

import pytest
from test_telegram_group_transport import core, group_harness

__all__ = ["core", "group_harness"]
_PRIVATE_ONLY = frozenset({"背包", "使用道具", "来信"})


@pytest.mark.asyncio
async def test_group_affinity_covers_public_catalog_and_responds_on_real_route(
    group_harness: Any,
) -> None:
    from src.plugins.yawn_core.affinity_commands import COMMAND_GROUP
    from src.plugins.yawn_core.command_catalog import get_registered_command_groups
    from src.plugins.yawn_core.platform.identity import Platform

    _, _, ask, _, _ = group_harness
    groups = {entry.plugin_id: entry for entry in get_registered_command_groups()}
    group_affinity = groups["yawn_telegram_group_affinity"]
    private_affinity = groups["yawn_telegram_affinity"]
    qq_aliases = {spec.name: frozenset(spec.aliases) for spec in COMMAND_GROUP.commands}
    private_aliases = {
        spec.name: frozenset(spec.aliases) for spec in private_affinity.commands
    }
    group_aliases = {
        spec.name: frozenset(spec.aliases) for spec in group_affinity.commands
    }
    assert group_aliases == qq_aliases
    original = {spec.name: spec for spec in COMMAND_GROUP.commands}
    for variant in (*group_affinity.commands, *private_affinity.commands):
        spec = original[variant.name]
        assert variant.aliases == spec.aliases
        assert variant.permission == spec.permission
        assert variant.feature == spec.feature
    assert group_aliases.keys() - private_aliases.keys() == {"好感周榜"}
    assert all(
        group_aliases[name] == aliases for name, aliases in private_aliases.items()
    )

    for spec in group_affinity.commands:
        assert spec.scope == "group"
        assert spec.feature == "checkin"
        assert spec.platforms == {Platform.TELEGRAM}
        for word in (spec.name, *spec.aliases):
            outgoing = await ask(f"/{word}@YawnBot")
            assert outgoing and outgoing != "当前会话未开启「签到」。", word
            if spec.name in _PRIVATE_ONLY:
                assert f"私聊发送 /{word}" in outgoing
            else:
                assert f"私聊发送 /{word}" not in outgoing
