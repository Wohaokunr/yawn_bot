"""The configured private matcher uses the existing affinity tool, read-only."""

from __future__ import annotations

import json
from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]


def _call(call_id: str, name: str, args: dict[str, object]) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


@pytest.mark.asyncio
async def test_configured_affinity_catalog_and_live_revocation(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.affinity_policy import AffinityPolicy
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.tool_handlers import affinity
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(
        private_agent_config, "private_agent_tool_disclosure", "progressive"
    )
    policy = AffinityPolicy()
    good = policy.item("shield")
    assert good is not None
    good.price = 89
    monkeypatch.setattr(affinity, "load_policy", lambda: policy)

    def forbid_state(*_: Any, **__: Any) -> None:
        pytest.fail("Telegram affinity must not use personal or mutating paths")

    for module, name in (
        (affinity, "overview_payload"),
        (affinity, "action_payload"),
        (affinity.economy, "buy_item"),
        (affinity.economy, "wallet"),
        (affinity.store, "load"),
        (affinity.store, "update"),
    ):
        monkeypatch.setattr(module, name, forbid_state)

    revoke_checkin = False
    results: list[list[dict[str, Any]]] = []

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        if messages[-1]["role"] == "tool":
            results.append(
                [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            )
            text = "公开目录可查。" if results[-1][1]["ok"] else "暂不能查好感目录。"
            return ChatCompletionMessage(role="assistant", content=text)
        hidden = next(
            tool["function"]["parameters"]["properties"]["tool"]["enum"]
            for tool in tools
            if tool["function"]["name"] == "use_tool"
        )
        assert "affinity" in hidden
        if revoke_checkin:
            # Simulate the existing permission changing after the provider has
            # received its schema, not before the original turn began.
            async with chat.factory() as db:
                db.add(
                    chat.feature(user_id=_STORAGE_ID, feature="checkin", enabled=False)
                )
                await db.commit()
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    _call("directory", "open_tools", {"family": "status"}),
                    _call(
                        "catalog",
                        "use_tool",
                        {"tool": "affinity", "args": {"action": "shop"}},
                    ),
                    _call(
                        "purchase",
                        "use_tool",
                        {
                            "tool": "affinity",
                            "args": {"action": "buy", "item": "shield"},
                        },
                    ),
                    _call(
                        "perks",
                        "use_tool",
                        {"tool": "affinity", "args": {"action": "perks"}},
                    ),
                ],
            }
        )

    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
    }
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None
    event = Event.parse_event(_update("好感商店有什么，等级权益是什么？"))
    try:
        await bot.handle_event(event)
        assert sent[-1]["text"] == "公开目录可查。"
        revoke_checkin = True
        await bot.handle_event(event)
        assert sent[-1]["text"] == "暂不能查好感目录。"
        config.pop(enrollment)
        count = len(sent)
        await bot.handle_event(event)
        assert len(sent) == count
    finally:
        matcher.destroy()

    granted, denied = results
    (leaf,) = granted[0]["result"]["tools"]
    assert leaf["tool"] == "affinity" and leaf["args"] == "action*: shop|perks"
    catalog = granted[1]["result"]
    assert set(catalog) == {"enabled", "shop"} and catalog["enabled"]
    (shield,) = [entry for entry in catalog["shop"] if entry["key"] == "shield"]
    assert shield["price"] == good.price and set(shield) == {
        "key",
        "name",
        "description",
        "price",
        "min_level",
    }
    assert set(granted[3]["result"]) == {"enabled", "all_levels"}
    assert denied[1]["error_code"] == denied[3]["error_code"] == "permission"
    assert granted[2]["error_code"] == denied[2]["error_code"] == "invalid_args"
