"""Telegram private catalog eligibility is pure and denies unknown capabilities."""

from __future__ import annotations

import importlib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from test_platform_identity import platform

if TYPE_CHECKING:
    from types import ModuleType

__all__ = ["platform"]


@pytest.fixture(scope="module")
def catalog(platform: Any) -> tuple[ModuleType, ModuleType, Any]:
    pkg = "src.plugins.yawn_core.yawn_agent"
    gate = importlib.import_module(f"{pkg}.adapters.telegram.private.tool_filter")
    tools = importlib.import_module(f"{pkg}.private.tools")
    chat = platform.ChatIdentity(
        platform.Platform.TELEGRAM, platform.IdentityKind.USER, "17"
    )
    return gate, tools, chat


def test_real_catalog_projection_never_modifies_qq_definition(catalog: Any) -> None:
    gate, tools, chat = catalog
    entries = tools.available_tools(computer=False)
    toolbox = tools.TOOLS_BY_NAME["toolbox"]
    before = tuple(toolbox.properties["op"]["enum"])
    assert gate.telegram_private_toolbox_ops(chat, entries) == (
        "calc",
        "convert",
        "date_diff",
        "date_add",
        "dice",
        "coin",
        "pick",
        "world_time",
    )
    assert "fortune" in before
    assert tuple(toolbox.properties["op"]["enum"]) == before
    assert (
        gate.telegram_private_toolbox_ops(chat, tools.available_tools(computer=True))
        == ()
    )


def test_selector_intersects_caller_catalog_and_audited_operations(
    catalog: Any,
) -> None:
    gate, tools, chat = catalog
    tool = replace(
        tools.TOOLS_BY_NAME["toolbox"],
        properties={
            "op": {"type": "string", "enum": ["coin", "new", "fortune", "calc", "coin"]}
        },
    )
    assert gate.telegram_private_toolbox_ops(chat, [tool]) == ("coin", "calc")
    assert gate.telegram_private_text_call_eligible(
        chat, [tool], "toolbox", {"op": "coin"}
    )
    assert not gate.telegram_private_text_call_eligible(
        chat, [tool], "toolbox", {"op": "pick"}
    )


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("toolbox", {"op": "fortune"}),
        ("toolbox", {"op": "new"}),
        ("toolbox", {}),
        ("toolbox", {"op": ["calc"]}),
        ("toolbox", '{"op":"calc"}'),
        ("run_code", {"op": "calc"}),
        ("recall", {}),
        ("use_tool", {"tool": "toolbox", "args": {"op": "calc"}}),
        ("open_tools", {"family": "computer"}),
        ("my_overview", {}),
        ("toolbox ", {"op": "calc"}),
    ],
)
def test_not_an_alias_or_meta_dispatcher(catalog: Any, name: str, args: object) -> None:
    gate, tools, chat = catalog
    assert not gate.telegram_private_text_call_eligible(
        chat, tools.PRIVATE_TOOLS, name, args
    )


@pytest.mark.parametrize("scope", ["qq", "group"])
def test_wrong_scope_is_not_a_telegram_private_capability(
    catalog: Any, platform: Any, scope: str
) -> None:
    gate, tools, _ = catalog
    chat = platform.ChatIdentity(
        platform.Platform.QQ if scope == "qq" else platform.Platform.TELEGRAM,
        platform.IdentityKind.USER if scope == "qq" else platform.IdentityKind.GROUP,
        "17",
    )
    assert gate.telegram_private_toolbox_ops(chat, tools.PRIVATE_TOOLS) == ()
    assert not gate.telegram_private_text_call_eligible(
        chat, tools.PRIVATE_TOOLS, "toolbox", {"op": "calc"}
    )


def test_malformed_or_ambiguous_definition_denies_all(catalog: Any) -> None:
    gate, tools, chat = catalog
    base = tools.TOOLS_BY_NAME["toolbox"]
    for pool in (
        [],
        [base, base],
        [replace(base, writes=True)],
        [replace(base, required=())],
        [replace(base, properties={})],
        [replace(base, properties={"op": "calc"})],
        [replace(base, properties={"op": {"type": "string", "enum": "calc"}})],
        [replace(base, properties={"op": {"type": "string", "enum": ["calc", True]}})],
    ):
        assert gate.telegram_private_toolbox_ops(chat, pool) == ()


def test_model_schema_has_only_audited_operations_and_is_detached(catalog: Any) -> None:
    gate, tools, chat = catalog
    toolbox = tools.TOOLS_BY_NAME["toolbox"]
    original = toolbox.properties["options"]["items"].copy()
    schema = gate.telegram_private_toolbox_schema(
        chat, tools.available_tools(computer=False)
    )
    assert schema is not None
    function = schema["function"]
    assert function["name"] == "toolbox"
    assert (
        "fortune" not in function["description"]
        and "虚拟电脑" not in function["description"]
    )
    params = function["parameters"]
    assert params["additionalProperties"] is False and params["required"] == ["op"]
    assert params["properties"]["op"]["enum"] == list(
        gate.telegram_private_toolbox_ops(chat, [toolbox])
    )
    params["properties"]["options"]["items"]["type"] = "integer"
    params["properties"]["op"]["enum"].append("fortune")
    assert toolbox.properties["options"]["items"] == original
    assert gate.telegram_private_toolbox_schema(chat, [toolbox]) == (
        gate.telegram_private_toolbox_schema(
            chat, tools.available_tools(computer=False)
        )
    )


def test_schema_never_advertises_missing_or_unrelated_parameters(catalog: Any) -> None:
    gate, tools, chat = catalog
    tool = replace(
        tools.TOOLS_BY_NAME["toolbox"],
        description="QQ-only secret",
        properties={
            "op": {"type": "string", "enum": ["calc", "coin", "fortune"]},
            "place": {"type": "string"},
            "private_field": {"type": "string"},
        },
    )
    fn = gate.telegram_private_toolbox_schema(chat, [tool])["function"]
    assert fn["parameters"]["properties"] == {
        "op": {"type": "string", "enum": ["coin"]}
    }
    assert fn["description"] == "Telegram 私聊文字小工具：coin 硬币"
    assert gate.telegram_private_toolbox_schema(chat, []) is None
    assert gate.telegram_private_toolbox_schema(chat, [tool, tool]) is None
