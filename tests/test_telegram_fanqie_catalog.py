"""The original public book catalog in Telegram private chats."""

from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import _update

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_telegram_catalog_reuses_provider_and_rechecks_permission(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_fanqie import telegram_catalog as catalog
    from src.plugins.yawn_core.yawn_fanqie.provider import BookSummary, RankCategory

    _, enable, sent, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    monkeypatch.setattr(catalog, "get_session", chat.factory)
    allowed = AsyncMock(return_value=True)
    monkeypatch.setattr(catalog, "check_feature_permission", allowed)
    provider = AsyncMock()
    provider.__aenter__.return_value = provider
    provider.search.return_value = [BookSummary("11", "猫的书", "猫作者")]
    provider.list_rank_categories.return_value = {
        "female": [RankCategory("101", "幻想")]
    }
    provider.list_rank_books.return_value = [BookSummary("12", "幻想小说", rank=1)]
    monkeypatch.setattr(catalog, "FanqieProvider", lambda _settings: provider)
    monkeypatch.delenv("FANQIE_TELEGRAM_CATALOG_ENABLED", raising=False)

    async def dispatch(text: str) -> None:
        await bot.handle_event(Event.parse_event(_update(text)))

    await dispatch("/番茄小说 搜索 猫")
    provider.search.assert_not_awaited()
    monkeypatch.setenv("FANQIE_TELEGRAM_CATALOG_ENABLED", "true")
    await dispatch("/番茄小说 搜索最热 猫")
    provider.search.assert_awaited_once_with("猫", order="hot")
    assert "猫的书" in sent[-1]["text"] and "ID：11" in sent[-1]["text"]
    assert "选择小说编号" not in sent[-1]["text"]
    assert allowed.await_args is not None
    assert allowed.await_args.args[:3] == (_STORAGE_ID, None, "fanqie")

    await dispatch("/番茄小说 榜单 新书榜 女频")
    assert "幻想" in sent[-1]["text"]
    provider.list_rank_books.assert_not_awaited()
    await dispatch("/番茄小说 榜单 新书榜 女频 幻想")
    provider.list_rank_books.assert_awaited_once_with(
        gender="female", rank_type="new", category_id="101"
    )
    assert "幻想小说" in sent[-1]["text"] and "ID：12" in sent[-1]["text"]

    allowed.side_effect = [True, False]
    count = len(sent)
    await dispatch("/番茄小说 搜索 猫")
    assert len(sent) == count
