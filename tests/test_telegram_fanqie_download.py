"""Synthetic private requests send one native TXT, never locked/oversize content."""

import json
from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_media_upload import _message, _success
from test_telegram_private_text_pilot import chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["public", "locked", "oversize"])
async def test_public_reader_download_uses_the_existing_provider_and_native_upload(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from src.plugins.yawn_core.yawn_fanqie import telegram_catalog as catalog
    from src.plugins.yawn_core.yawn_fanqie import telegram_download as download
    from src.plugins.yawn_core.yawn_fanqie.provider import (
        BookSummary,
        ChapterContent,
        ChapterRef,
    )

    _, enable, sent, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    monkeypatch.setattr(catalog, "get_session", chat.factory)
    monkeypatch.setattr(
        catalog, "check_feature_permission", AsyncMock(return_value=True)
    )
    monkeypatch.setenv("FANQIE_TELEGRAM_CATALOG_ENABLED", "true")
    monkeypatch.setenv("FANQIE_TELEGRAM_DOWNLOAD_ENABLED", "true")
    monkeypatch.setattr(download.config, "fanqie_max_file_bytes", 1024)
    provider = AsyncMock()
    provider.__aenter__.return_value = provider
    provider.resolve_book_reference.return_value = BookSummary(
        "12345678", "猫的书", "猫作者"
    )
    provider.list_chapters.return_value = [
        ChapterRef("100001", "第一章", 1, is_locked=case == "locked"),
    ]
    body = "合成正文" if case != "oversize" else "合成正文" * 1024
    provider.fetch_chapter.return_value = ChapterContent("100001", "第一章", body)
    monkeypatch.setattr(download, "FanqieProvider", lambda _settings: provider)

    uploads = []
    request = type(bot.adapter).request

    async def wire(adapter: Any, setup: Any) -> Any:
        if setup.url.path.endswith("/sendDocument"):
            uploads.append(setup)
            return _success(_message(91, TELEGRAM_ID))
        return await request(adapter, setup)

    monkeypatch.setattr(type(bot.adapter), "request", wire)
    await bot.handle_event(Event.parse_event(_update("/番茄小说 下载 12345678 1-1")))
    if case == "locked":
        provider.fetch_chapter.assert_not_awaited()
        assert not uploads and "未开放" in sent[-1]["text"]
    else:
        provider.fetch_chapter.assert_awaited_once_with(
            "100001", book_id="12345678", public_page_only=True
        )
        if case == "oversize":
            assert not uploads and "上限" in sent[-1]["text"]
        else:
            (upload,) = uploads
            assert upload.data["chat_id"] == str(TELEGRAM_ID)
            assert upload.files[0][1][1].decode() == (
                "书名：猫的书\n作者：猫作者\n\n第1章 第一章\n\n合成正文\n"
            )


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_official_only_export_never_fetches_a_preview_from_other_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_fanqie.config import Config
    from src.plugins.yawn_core.yawn_fanqie.provider import (
        ChapterUnavailable,
        FanqieProvider,
    )

    chapter = {
        "title": "合成章节",
        "needPay": 0,
        "isPaidPublication": False,
        "isPaidStory": False,
        "chapterWordNumber": "2000",
        "content": "官网免费预览内容" * 12,
    }

    async def public_page(*_args: object) -> str:
        return (
            "<script>window.__INITIAL_STATE__="
            + json.dumps({"reader": {"chapterData": chapter}}, ensure_ascii=False)
            + ";</script>"
        )

    fallback = AsyncMock(side_effect=AssertionError("no fallback allowed"))
    monkeypatch.setattr(FanqieProvider, "_page", public_page)
    monkeypatch.setattr(FanqieProvider, "_app_protocol_chapter", fallback)
    monkeypatch.setattr(FanqieProvider, "_third_party_chapter", fallback)
    monkeypatch.setattr(FanqieProvider, "_third_party_proxy_chapter", fallback)
    provider = FanqieProvider(Config())
    with pytest.raises(ChapterUnavailable, match="只返回预览"):
        await provider.fetch_chapter(
            "100001", book_id="12345678", public_page_only=True
        )
    chapter["needPay"] = 1
    with pytest.raises(ChapterUnavailable, match="未明确标记为免费"):
        await provider.fetch_chapter(
            "100001", book_id="12345678", public_page_only=True
        )
    fallback.assert_not_awaited()
