"""The registered Telegram entry shares web tools but not QQ personal quotas."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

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
async def test_registered_private_search_fetch_off_quota_and_revocation(  # noqa: PLR0915
    pilot: Any, chat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent import (
        private_store,
        private_tool_catalog,
    )
    from src.plugins.yawn_core.yawn_agent import (
        telegram_private_pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent import (
        web_search_client as client,
    )
    from src.plugins.yawn_core.yawn_agent import (
        web_search_policy as policy,
    )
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

    def forbid_qq(*_: object) -> None:
        pytest.fail("Telegram called the QQ personal store")

    class SyntheticProvider:
        async def search(self, query: str, **_kwargs: Any) -> client.SearchResponse:
            provider.append(("search", query))
            hit = client.SearchHit(title="测试结果", url=site, summary="离线摘要")
            return client.SearchResponse(query, (hit,), 1, 0)

        async def fetch(self, url: str) -> client.FetchedPage:
            provider.append(("fetch", url))
            return client.FetchedPage(url, "测试正文", "离线正文", 0)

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
    finally:
        matcher.destroy()
