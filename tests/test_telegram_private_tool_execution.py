"""Telegram runs only explicitly allowed text operations, without QQ or I/O."""

from datetime import datetime, timezone
from typing import Any

import pytest
from test_telegram_private_tool_filter import catalog, platform

__all__ = ["catalog", "platform"]

_NOW = datetime(2026, 12, 5, 23, 14, tzinfo=timezone.utc)


@pytest.fixture
def call(catalog: Any) -> Any:
    from src.plugins.yawn_core.yawn_agent.telegram_private_tool_execution import (
        run_telegram_private_text_tool,
    )

    _, tools, chat = catalog

    def invoke(
        args: Any, *, name: str = "toolbox", target: Any = chat, enabled: bool = True
    ) -> Any:
        pool = tools.available_tools(computer=False) if enabled else ()
        return run_telegram_private_text_tool(target, pool, name, args, now=_NOW)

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
