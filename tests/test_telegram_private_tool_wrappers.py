"""Telegram wrapper tests share no global QQ catalog or execution context."""

from datetime import datetime, timezone
from typing import Any

import pytest
from test_telegram_private_tool_filter import catalog, platform

__all__ = ["catalog", "platform"]

_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


@pytest.fixture
def invoke(catalog: Any) -> Any:
    from src.plugins.yawn_core.yawn_agent.telegram_private_tool_wrappers import (
        run_telegram_private_tool_wrapper,
    )

    _, tools, chat = catalog

    def call(
        name: str, args: Any, *, enabled: bool = True, target: Any = chat
    ) -> dict[str, Any]:
        available = tools.available_tools(computer=False) if enabled else []
        return run_telegram_private_tool_wrapper(
            target, iter(available), name, args, now=_NOW
        )

    return call


def test_open_discloses_only_telegram_toolbox_in_current_turn(invoke: Any) -> None:
    (schema,) = invoke("open_tools", {"family": "toolbox"})["tools"]
    tool = schema["function"]
    ops = tool["parameters"]["properties"]["op"]["enum"]
    assert tool["name"] == "toolbox" and "calc" in ops and "fortune" not in ops
    assert "error" in invoke("open_tools", {"family": "toolbox"}, enabled=False)


def test_use_rechecks_current_scope_and_leaf_even_after_open(
    invoke: Any, platform: Any
) -> None:
    args = {"tool": "toolbox", "args": {"op": "calc", "expression": "29 + 13"}}
    assert "tools" in invoke("open_tools", {"family": "toolbox"})
    assert "error" in invoke("use_tool", args, enabled=False)
    qq = platform.ChatIdentity(platform.Platform.QQ, platform.IdentityKind.USER, "17")
    assert "error" in invoke("use_tool", args, target=qq)
    assert invoke("use_tool", args)["result"] == 42  # noqa: PLR2004
    assert "error" in invoke("use_tool", {"tool": "toolbox", "args": {"op": "fortune"}})


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("open_tools", {"family": "computer"}),
        ("open_tools", {"family": "toolbox", "extra": True}),
        ("open_tools", {"family": ["toolbox"]}),
        (
            "use_tool",
            {"tool": "use_tool", "args": {"tool": "toolbox", "args": {"op": "coin"}}},
        ),
        ("use_tool", {"tool": "open_tools", "args": {"family": "toolbox"}}),
        ("use_tool", {"tool": "toolbox ", "args": {"op": "coin"}}),
        ("use_tool", {"tool": "toolbox", "args": '{"op":"coin"}'}),
        ("toolbox", {"op": "coin"}),
    ],
)
def test_rejects_nested_wrappers_unrelated_families_and_unknown_shapes(
    invoke: Any, name: str, args: dict[str, Any]
) -> None:
    assert list(invoke(name, args)) == ["error"]
