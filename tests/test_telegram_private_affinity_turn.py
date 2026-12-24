"""The configured private matcher uses the existing affinity tool, read-only."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_personal_tools import _client
from test_telegram_private_sticker_command import _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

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
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.tools.handlers import affinity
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


@pytest.mark.asyncio
async def test_explicit_affinity_bag_is_read_only_and_uses_telegram_account(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core import affinity_store

    monkeypatch.setattr(affinity_store, "affinity_root", lambda: tmp_path)
    affinity_store.save(_STORAGE_ID, {"inventory": {"shield": 99}})
    scope = _scope("12")
    assert scope.actor.storage_user_id == _STORAGE_ID
    expected_count = 2
    with affinity_store.user_files(_STORAGE_ID, scope.actor.user):
        affinity_store.save(_STORAGE_ID, {"inventory": {"shield": expected_count}})
    record_path = tmp_path / "users" / "telegram" / f"{TELEGRAM_ID}.json"
    before = record_path.read_bytes()
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    try:
        assert not (await ask("你好呀", "affinity", {"action": "bag"}))["ok"]
        result = await ask("查看我的好感背包", "affinity", {"action": "bag"})
        assert result["ok"] and set(result["result"]) == {"enabled", "bag"}
        (item,) = result["result"]["bag"]["items"]
        assert item["key"] == "shield" and item["count"] == expected_count
        denied = await ask(
            "查看我的好感背包",
            "affinity",
            {
                "action": "bag",
                "user_id": TELEGRAM_ID + 1,
            },
        )
        assert not denied["ok"]
        assert record_path.read_bytes() == before
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_owner_projected_views_are_read_only_and_exclude_group_events(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from test_telegram_private_personal_tools import _db_tables

    from src.plugins.yawn_core import affinity as core_affinity
    from src.plugins.yawn_core import affinity_store
    from src.plugins.yawn_core.data_models.affinity_event import AffinityEvent
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.tools.handlers import affinity

    monkeypatch.setattr(affinity_store, "affinity_root", lambda: tmp_path)
    monkeypatch.setattr(core_affinity, "_missing_since", None)
    await _db_tables(chat, AffinityEvent)
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    scope = _scope("12")
    with affinity_store.user_files(_STORAGE_ID, scope.actor.user):
        affinity_store.save(
            _STORAGE_ID,
            {
                "nickname": "不传这个称呼",
                "inventory": {"shield": 46},
                "moments": [{"reason": "不传这条回忆"}],
                "letters": [{"sent": True, "text": "不传这封信"}],
                "badges": {"first_gift": "2026-12-01"},
            },
        )
    state = tmp_path / "users" / "telegram" / f"{TELEGRAM_ID}.json"
    before = state.read_bytes()
    async with chat.factory() as db:
        user = await db.get(chat.user, _STORAGE_ID)
        user.affinity = 245
        for gid, source in (
            (None, "private_chat"),
            (-33, "group_chat"),
            (None, "不传来源"),
        ):
            db.add(
                AffinityEvent(
                    user_id=_STORAGE_ID,
                    group_id=gid,
                    source=source,
                    day=now_beijing().date(),
                    note="不传备注",
                    balance_after=245,
                    delta=2,
                )
            )
        await db.commit()

    def no_write(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("A projected view cannot settle rewards or query wallets.")

    monkeypatch.setattr(affinity_store, "update", no_write)
    monkeypatch.setattr(affinity.economy, "wallet", no_write)
    try:
        for action, label, projection in (
            ("overview", "好感概况", "next_level_unlocks"),
            ("perks", "好感权益", "perks"),
            ("shop", "好感商店折扣", "shop"),
            ("gifts", "好感礼物", "gifts"),
            ("quests", "好感任务", "quests"),
            ("weekly", "好感周任务", "weekly"),
            ("bond", "好感羁绊", "bond"),
            ("badges", "羁绊徽章", "badges"),
        ):
            response = await ask(f"查看我的{label}", "affinity", {"action": action})
            assert response["ok"], (action, response)
            data = response["result"]
            assert (
                data["level"] == core_affinity.level_for(245).name
                and projection in data
            )
            assert not {"bag", "checkin_points", "call_them", "points"} & data.keys()
            assert "不传" not in str(data) and "to_next" not in str(data)
            if action == "shop":
                assert data["shop"] and all("have" not in row for row in data["shop"])
        for label, view, key in (
            ("好感等级", "relationship", "overall"),
            ("好感进度", "affinity_progress", "progress"),
            ("好感来源", "affinity_sources", "sources"),
            ("好感变化", "affinity_history", "events"),
        ):
            response = await ask(f"查询我的{label}", "my_status", {"view": view})
            assert response["ok"], (view, response)
            data = response["result"]
            assert key in data and "不传" not in str(data)
            if key in {"sources", "events"}:
                assert [item["source"] for item in data[key]] == [
                    core_affinity.SOURCE_RULES["private_chat"].label
                ]
        assert not (await ask("查看我的好感任务", "affinity", {"action": "bond"}))["ok"]
        assert not (
            await ask(
                "查看我的好感任务", "affinity", {"action": "buy", "item": "shield"}
            )
        )["ok"]
        async with chat.factory() as db:
            db.add(chat.feature(user_id=_STORAGE_ID, feature="checkin", enabled=False))
            await db.commit()
        assert not (await ask("查看我的好感概况", "affinity", {"action": "overview"}))[
            "ok"
        ]
        assert state.read_bytes() == before
    finally:
        matcher.destroy()
