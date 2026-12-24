"""The registered Telegram entry shares web tools but not QQ personal quotas."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from openai.types.chat import ChatCompletionMessage
from test_telegram_private_shared_todo import _call, _event, _proposal
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_registered_private_search_fetch_off_quota_and_revocation(  # noqa: C901, PLR0915
    pilot: Any, chat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        store as private_store,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        tool_catalog as private_tool_catalog,
    )
    from src.plugins.yawn_core.yawn_agent.web_search import client, policy
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(private_agent_config, "private_agent_web_daily", 0)
    monkeypatch.setattr(private_tool_catalog, "disclosure_mode", lambda: "full")
    monkeypatch.setattr(policy, "STATE_DIR", tmp_path)
    monkeypatch.setattr(client, "find_api_key", lambda: "test-only")
    flag = "YAWN_TELEGRAM_PRIVATE_PILOT_WEB_DAILY"
    enrollment = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
    env = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": enrollment,
    }
    provider: list[tuple[str, str]] = []
    payloads: list[list[dict[str, Any]]] = []
    site = "https://example.com/read"
    revoke_during = ""
    hidden_result = "撤权后的正文不能交给模型"

    def forbid_qq(*_: object) -> None:
        pytest.fail("Telegram called the QQ personal store")

    class SyntheticProvider:
        async def search(self, query: str, **_kwargs: Any) -> client.SearchResponse:
            provider.append(("search", query))
            if revoke_during == "search":
                env[flag] = "0"
            summary = hidden_result if revoke_during == "search" else "离线摘要"
            hit = client.SearchHit(title="测试结果", url=site, summary=summary)
            return client.SearchResponse(query, (hit,), 1, 0)

        async def fetch(self, url: str) -> client.FetchedPage:
            provider.append(("fetch", url))
            if revoke_during == "fetch":
                settings = policy.load_settings().model_copy(
                    update={"fetch_enabled": False},
                )
                policy.save_settings(settings)
            body = hidden_result if revoke_during == "fetch" else "离线正文"
            return client.FetchedPage(url, "测试正文", body, 0)

    monkeypatch.setattr(client, "DeepSeekWebClient", SyntheticProvider)
    monkeypatch.setattr(private_store, "update", forbid_qq)

    async def complete(
        messages: Any, tools: Any, **_kwargs: Any
    ) -> ChatCompletionMessage:
        user = next(
            message["content"]
            for message in reversed(messages)
            if message["role"] == "user"
        )
        if messages[-1]["role"] == "tool":
            result = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            payloads.append(result)
            if user == "查公开资料" and len(result) == 1:
                assert result[0]["result"]["results"][0]["ref"] == "w1"
                return _proposal(_call("read-next", "web_fetch", {"target": "w1"}))
            return ChatCompletionMessage(role="assistant", content="已处理。")
        names = {tool["function"]["name"] for tool in tools}
        if user == "未开启":
            assert names.isdisjoint({"web_search", "web_fetch"})
            return ChatCompletionMessage(role="assistant", content="工具未开启。")
        assert {"web_search", "web_fetch"} <= names
        if user == "中途关闭":
            env[flag] = "0"
        if user == "抓取返回前关闭":
            return _proposal(_call("read-direct", "web_fetch", {"target": site}))
        return _proposal(_call("find", "web_search", {"query": "公开资料"}))

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=env, complete=complete
    )
    assert matcher is not None
    try:
        await bot.handle_event(_event("未开启", 30))
        assert not provider and not await asyncio.to_thread(
            lambda: list(tmp_path.rglob("*.json"))
        )
        env[flag] = "2"
        await bot.handle_event(_event("查公开资料", 31))
        assert provider == [("search", "公开资料"), ("fetch", site)]
        assert payloads[-1][-1]["ok"]
        await bot.handle_event(_event("超过额度", 32))
        assert payloads[-1][0]["error_code"] == "quota"
        await bot.handle_event(_event("中途关闭", 33))
        assert payloads[-1][0]["error_code"] == "permission"
        assert provider == [("search", "公开资料"), ("fetch", site)]
        ledger = (
            tmp_path
            / "telegram_private"
            / bot.self_id
            / str(TELEGRAM_ID)
            / f"{_STORAGE_ID}.json"
        )
        stored = await asyncio.to_thread(ledger.read_text)
        assert json.loads(stored)["flags"]["web_used"] == len(provider)
        assert "公开资料" not in stored
        assert sent[-1]["text"] == "已处理。"
        # The external request was already made and remains charged. No response
        # body or reference may reach the model after the scoped grant is lost.
        for revoked, text in (
            ("search", "搜索返回前关闭"), ("fetch", "抓取返回前关闭"),
        ):
            revoke_during = revoked
            env[flag] = "10"
            seen = len(provider)
            await bot.handle_event(_event(text, 34 + int(revoked == "fetch")))
            query = site if revoked == "fetch" else "公开资料"
            assert provider[seen:] == [(revoked, query)]
            assert payloads[-1][0]["error_code"] == "permission"
            assert hidden_result not in str(payloads[-1])
        final_ledger = await asyncio.to_thread(ledger.read_text)
        assert json.loads(final_ledger)["flags"]["web_used"] == len(provider)
        assert hidden_result not in final_ledger
    finally:
        matcher.destroy()
        policy.reset_state_for_tests()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_scoped_web_bonus_and_config_never_use_qq_or_another_bot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:

    from test_telegram_private_sticker_command import _scope

    from src.plugins.yawn_core import affinity_perks, affinity_policy
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.web_scope import (
        telegram_private_web_scope,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        services as private_services,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        store as private_store,
    )
    from src.plugins.yawn_core.yawn_agent.private.tools import PrivateToolContext
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError
    from src.plugins.yawn_core.yawn_agent.web_search import (
        client as web_search_client,
    )
    from src.plugins.yawn_core.yawn_agent.web_search import (
        policy as web_search_policy,
    )

    allowed = AsyncMock(return_value=True)
    monkeypatch.setattr(web_search_policy, "STATE_DIR", tmp_path / "usage")
    monkeypatch.setattr(web_search_policy, "_store", web_search_policy._Store())
    monkeypatch.setattr(web_search_client, "find_api_key", lambda: "offline")
    monkeypatch.setattr(affinity_perks, "_points", {})
    policy = affinity_policy.AffinityPolicy()
    monkeypatch.setattr(affinity_perks, "load_policy", lambda: policy)
    forbid_qq = AsyncMock(side_effect=AssertionError("not the QQ ledger"))
    monkeypatch.setattr(private_store, "update", forbid_qq)
    owner = _scope("39")
    assert telegram_private_web_scope(owner, 0, allowed) is None
    scope = telegram_private_web_scope(owner, 1, allowed)
    assert scope is not None
    ctx = PrivateToolContext(
        session=None, user_id=_STORAGE_ID, bot_id=39, groups=[],
        now=datetime(2026, 12, 7, tzinfo=timezone.utc), scoped_web=scope,
    )
    reserve = private_services._web_reserve
    for wrong in (replace(ctx, bot_id=40), replace(ctx, user_id=TELEGRAM_ID)):
        with pytest.raises(ToolError, match="未授权"):
            await reserve(wrong, "search")
    assert not scope.ledger.exists()
    affinity_perks.remember_points(TELEGRAM_ID, 50000)
    assert scope.effective_daily() == 1
    await reserve(ctx, "search")
    with pytest.raises(ToolError, match="用完了"):
        await reserve(ctx, "fetch")
    affinity_perks.remember_points(_STORAGE_ID, 50000)
    assert scope.effective_daily() > 1
    assert replace(scope, daily=100).effective_daily() == 100  # noqa: PLR2004
    await reserve(ctx, "fetch")
    policy = policy.model_copy(update={"enabled": False})
    with pytest.raises(ToolError, match="用完了"):
        await reserve(ctx, "search")
    settings = web_search_policy.WebSearchSettings()
    for changes, kind, reason in (
        ({"enabled": False}, "search", "关闭"),
        ({"fetch_enabled": False}, "fetch", "抓取"),
        ({"global_daily_calls": 0}, "search", "总预算"),
        ({"max_calls_per_turn": 1}, "search", "这一轮"),
    ):
        web_search_policy.save_settings(settings.model_copy(update=changes))
        with pytest.raises(ToolError, match=reason):
            await reserve(ctx, kind)
    web_search_policy.save_settings(settings)
    monkeypatch.setattr(web_search_client, "find_api_key", lambda: None)
    with pytest.raises(ToolError, match="密钥"):
        await reserve(ctx, "search")
    ledger = json.loads(await asyncio.to_thread(scope.ledger.read_text))
    assert ledger["flags"]["web_used"] == 2  # noqa: PLR2004
    forbid_qq.assert_not_called()
