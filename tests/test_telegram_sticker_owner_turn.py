"""SDK event through original QQ tool router, synthetic actor/adapter only."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from test_scoped_private_sticker_search import _row, _seed
from test_telegram_private_sticker_command import _PNG, _directory, _scope
from test_telegram_private_sticker_intake import _collect
from test_telegram_private_sticker_search_turn import _call
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_member_private_sticker_crud_via_scoped_router(  # noqa: PLR0915
    pilot: Any, chat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_intake as intake,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        sticker_tool as private_sticker_tool,
    )
    from src.plugins.yawn_core.yawn_agent.stickers import (
        policy as sticker_policy,
    )
    from src.plugins.yawn_core.yawn_agent.stickers import (
        self_service as sticker_self_service,
    )
    from src.plugins.yawn_core.yawn_agent.stickers.library import (
        read_scoped_private_stickers,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(
        private_agent_config, "private_agent_tool_disclosure", "progressive"
    )
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    # This transport fixture uses a one-pixel PNG; the real policy now checks shape.
    policy = sticker_policy.StickerSettings(steal_photos=True, steal_min_side=0)
    for module in (sticker_policy, private_sticker_tool, intake, sticker_self_service):
        monkeypatch.setattr(module, "load_settings", lambda: policy)
    qq = Mock(side_effect=AssertionError("must not access QQ catalog"))
    for module in (private_sticker_tool, sticker_self_service):
        monkeypatch.setattr(module, "all_stickers", qq)
    download = AsyncMock(return_value=_PNG)
    monkeypatch.setattr(intake.TelegramFileDownload, "download", download)
    root = _directory(tmp_path, _scope(bot.self_id))
    index = _seed(
        root,
        [
            _row("own", "晚安猫", source="member"),
            _row("foreign", "别人的猫", source="member", added_by=42),
            _row("group", "别群的猫", source="member", groups=[-100]),
        ],
        keep=True,
    )
    other = _seed(
        _directory(tmp_path, _scope(bot.self_id, user=TELEGRAM_ID + 1)),
        [_row("own", "晚安猫", source="member")],
    )
    untouched = other.read_bytes()
    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
        "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
        "YAWN_TELEGRAM_PRIVATE_STICKER_INTAKE": "1",
    }
    results: list[dict[str, Any]] = []
    expected: dict[str, str] = {}
    revoke = False

    async def complete(messages: Any, tools: Any, **_: Any) -> ChatCompletionMessage:
        assert tools and "别群的猫" not in str(messages)
        if messages[-1]["role"] == "tool":
            results.extend(
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            )
            return ChatCompletionMessage(role="assistant", content="收到。")
        if revoke:
            config[enrollment] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    _call(
                        "forged",
                        "use_tool",
                        {
                            "tool": "stickers",
                            "args": {"action": "remove", "name": "别人的猫"},
                        },
                    ),
                    _call("right", "use_tool", {"tool": "stickers", "args": expected}),
                    _call("replay", "use_tool", {"tool": "stickers", "args": expected}),
                ],
            }
        )

    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None

    async def ask(text: str, action: str, **params: str) -> dict[str, Any]:
        nonlocal expected
        expected = {"action": action, **params}
        before = len(results)
        raw = _collect(text) if action == "steal" else _update(text)
        raw["message"]["message_id"] = 100 + before
        await bot.handle_event(Event.parse_event(raw))
        assert len(results) == before + 3
        assert not results[-3]["ok"] and not results[-1]["ok"]
        assert results[-2]["ok"], results[-2]
        return results[-2]["result"]

    try:
        mine = await ask("查看我的表情", "mine")
        assert mine["count"] == 1 and mine["stickers"][0]["name"] == "晚安猫"
        assert (await ask("我的表情统计", "stats"))["from_him"] == 1
        assert (
            await ask(
                "重命名我的表情：晚安猫|小困猫",
                "rename",
                name="晚安猫",
                new_name="小困猫",
            )
        )["renamed"]
        assert "小困猫" in [i.name for i in read_scoped_private_stickers(root)]
        assert (await ask("开启我的表情保护", "protect"))["protected"]
        assert not (await ask("收藏我的表情：早安猫", "steal", name="早安猫"))["done"]
        download.assert_not_awaited()
        assert not (await ask("关闭我的表情保护", "unprotect"))["protected"]
        assert (await ask("收藏我的表情：早安猫", "steal", name="早安猫"))["done"]
        download.assert_awaited_once()
        assert (await ask("删除我的表情：小困猫", "remove", name="小困猫"))["removed"]
        assert not {"小困猫", "早安猫"}.intersection(
            i.name for i in read_scoped_private_stickers(root)
        )
        payload = json.loads(index.read_bytes())
        assert payload["keep"] and payload["stickers"][0]["deleted_at"]
        assert payload["stickers"][-1]["status"] == "pending"
        revoke = True
        expected = {"action": "remove", "name": "早安猫"}
        await bot.handle_event(Event.parse_event(_update("删除我的表情：早安猫")))
        assert json.loads(index.read_bytes()) == payload
        assert other.read_bytes() == untouched
        qq.assert_not_called()
    finally:
        matcher.destroy()
