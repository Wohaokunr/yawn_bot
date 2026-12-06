"""Exercise the per-group check-in gate through the Telegram update pipeline."""

import importlib
from typing import Any

import pytest
from test_telegram_group_transport import GROUP_ID, core, group_harness

__all__ = ["core", "group_harness"]

_DENIED = "当前会话未开启「签到」。"
_WRITE_ARGUMENTS = {
    "/叫我": " 本群称呼",
    "/好感任务": " 领取",
    "/每日任务": " 领取",
    "/周任务": " 领取",
    "/送礼": " 糖果",
    "/兑换": " 棒棒糖",
    "/使用道具": " 棒棒糖",
}


@pytest.mark.asyncio
async def test_group_affinity_switch_blocks_all_commands_only_in_that_group(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, ask, role, _ = group_harness
    plugin = importlib.import_module("src.plugins.yawn_telegram_affinity")

    def unexpected_dispatch(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("disabled Telegram group entered affinity business logic")

    other_group = GROUP_ID - 1
    role["status"] = "administrator"
    assert "本群好感：" in await ask("/好感")
    assert "本群好感：" in await ask("/好感", group_id=other_group)
    assert "本群已关闭" in await ask("/群管理 关闭 签到")

    with monkeypatch.context() as disabled:
        for handler in (
            "_member_affinity_action",
            "_send_group_gift",
            "_group_buy",
            "total_group_affinity",
            "weekly_group_affinity",
        ):
            disabled.setattr(plugin, handler, unexpected_dispatch)
        disabled.setattr(plugin.store, "user_files", unexpected_dispatch)
        for name in plugin._PUBLIC_GROUP_VIEWS:
            disabled.setitem(plugin._PUBLIC_GROUP_VIEWS, name, unexpected_dispatch)

        # Pull names and aliases from the public command specs so new routes
        # are exercised as well, without deriving them from the matcher table.
        commands = {
            f"/{word}"
            for spec in plugin._GROUP_SPECS
            for word in (spec.name, *spec.aliases)
        }
        assert _WRITE_ARGUMENTS.keys() <= commands
        for command in sorted(commands):
            message = f"{command}@YawnBot{_WRITE_ARGUMENTS.get(command, '')}"
            assert await ask(message) == _DENIED, command

    assert await ask("/我的好感") == _DENIED
    assert "本群好感：" in await ask("/我的好感", group_id=other_group)
    assert "本群已开启" in await ask("/群管理 开启 签到")
    assert "本群好感：" in await ask("/我的好感")
