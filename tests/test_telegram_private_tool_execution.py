"""Telegram runs only explicitly allowed text operations, without QQ or I/O."""

from datetime import datetime, timezone
from typing import Any

import pytest
from test_telegram_private_tool_filter import catalog, platform

__all__ = ["catalog", "platform"]

_NOW = datetime(2026, 12, 5, 23, 14, tzinfo=timezone.utc)


@pytest.fixture
def call(catalog: Any) -> Any:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        tool_execution,
    )

    _, tools, chat = catalog

    def invoke(
        args: Any, *, name: str = "toolbox", target: Any = chat, enabled: bool = True
    ) -> Any:
        pool = tools.available_tools(computer=False) if enabled else ()
        return tool_execution.run_telegram_private_text_tool(
            target, pool, name, args, now=_NOW
        )

    return invoke


@pytest.mark.parametrize(
    ("args", "key", "expected"),
    [
        ({"op": "calc", "expression": "2 + 3"}, "result", 5),
        (
            {"op": "convert", "value": 1, "from_unit": "公里", "to_unit": "m"},
            "result",
            1000,
        ),
        ({"op": "date_diff", "start": "今天", "end": "明天"}, "days", 1),
        ({"op": "date_add", "start": "今天", "days": 2}, "date", "2026-12-07"),
        ({"op": "dice", "count": 2}, "sides", 6),
        ({"op": "world_time", "place": "东京"}, "time", "2026-12-06 08:14"),
    ],
)
def test_audited_toolbox_operations_return_local_results(
    call: Any, args: dict[str, Any], key: str, expected: Any
) -> None:
    assert call(args)[key] == expected


def test_random_operations_are_bounded(call: Any) -> None:
    assert call({"op": "coin"})["result"] in {"正面", "反面"}
    assert call({"op": "pick", "options": ["A", "B"]})["picked"] in {"A", "B"}


@pytest.mark.parametrize(
    "args",
    [
        {"op": "calc", "expression": "1 / 0"},
        {"op": "calc", "expression": "(-1)**0.5"},
        {"op": "calc", "expression": "1", "place": "东京"},
        {"op": "calc", "expression": "1", 42: None},
        {"op": "convert", "value": "inf", "from_unit": "m", "to_unit": "km"},
        {"op": "convert", "value": 1e308, "from_unit": "m", "to_unit": "mm"},
        {"op": "date_add", "start": "9999-12-31", "days": 1},
        {"op": "dice", "count": 21},
        {"op": "pick", "options": ["A", {"bad": "item"}]},
        {"op": "pick", "options": ["A", "b" * 121]},
    ],
)
def test_bad_arguments_get_generic_error_without_reflecting_input(
    call: Any, args: Any
) -> None:
    assert call(args) == {"error": "小工具的参数无效或超出范围，请检查后再试。"}


def test_unavailable_scope_operation_and_wrapper_are_denied(
    call: Any, platform: Any
) -> None:
    qq = platform.ChatIdentity(platform.Platform.QQ, platform.IdentityKind.USER, "17")
    calc = {"op": "calc", "expression": "1"}
    expected = {"error": "Telegram 私聊暂不支持这个工具或操作。"}
    assert call(calc, target=qq) == expected
    assert call(calc, enabled=False) == expected
    assert call(calc, name="use_tool") == expected
    assert call({"op": "fortune"}) == expected


@pytest.mark.asyncio
async def test_both_private_entries_dispatch_through_the_same_toolbox(
    catalog: Any, call: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from src.plugins.yawn_core.yawn_agent.private import toolbox as private_toolbox

    _, qq_tools, _ = catalog
    qq = qq_tools.PrivateToolContext(
        session=None, user_id=12345, bot_id=1, groups=[], now=_NOW
    )
    shared = Mock(wraps=private_toolbox.run_toolbox)
    monkeypatch.setattr(private_toolbox, "run_toolbox", shared)
    args = {"op": "convert", "value": "1", "from_unit": "公里", "to_unit": "m"}

    qq_output = await qq_tools.execute_private_tool("toolbox", args, qq)
    telegram_output = call(args)
    assert qq_output["ok"] and qq_output["result"] == telegram_output
    assert telegram_output["result"] == 1000  # noqa: PLR2004
    qq_dispatch, telegram_dispatch = shared.call_args_list
    assert qq_dispatch.kwargs["qq_user_id"] == qq.user_id
    assert "qq_user_id" not in telegram_dispatch.kwargs

    fortune = await qq_tools.execute_private_tool("toolbox", {"op": "fortune"}, qq)
    assert fortune["result"] == private_toolbox.daily_fortune(qq.user_id, _NOW.date())
    assert call({"op": "fortune"}) == {"error": "Telegram 私聊暂不支持这个工具或操作。"}
    with pytest.raises(private_toolbox.ToolboxError, match="未知操作"):
        private_toolbox.run_toolbox(
            {"op": "fortune"}, today=_NOW.date(), world_time_at=_NOW
        )


@pytest.mark.asyncio
async def test_qq_world_time_still_uses_the_live_clock(
    catalog: Any, call: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta
    from types import SimpleNamespace

    from src.plugins.yawn_core.yawn_agent.private import services as private_services

    _, qq_tools, _ = catalog
    live = _NOW + timedelta(days=1)
    monkeypatch.setattr(
        private_services, "datetime", SimpleNamespace(now=lambda _tz: live)
    )
    qq = qq_tools.PrivateToolContext(
        session=None, user_id=12345, bot_id=1, groups=[], now=_NOW
    )
    args = {"op": "world_time", "place": "UTC"}
    qq_output = await qq_tools.execute_private_tool("toolbox", args, qq)
    assert qq_output["result"]["time"] == live.strftime("%Y-%m-%d %H:%M")
    assert call(args)["time"] == _NOW.strftime("%Y-%m-%d %H:%M")
