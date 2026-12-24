"""Real registered Telegram ingress, QQ prompts, persisted jobs and local replies."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
import pytest_asyncio
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Response
from sqlalchemy import select
from test_telegram_media_upload import _message, _success
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]
_ROOM = -10011
_GROUP = -87


@pytest_asyncio.fixture
async def library(  # noqa: PLR0915 - synthetic QQ queue and TG event boundary
    chat: Any,
    tmp_path: Any,
    pilot: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        member as telegram_group_member,
    )
    from src.plugins.yawn_core.yawn_fanqie import (
        state,
        telegram_catalog,
        telegram_queue_delivery,
        telegram_selection,
    )
    from src.plugins.yawn_core.yawn_fanqie.models import (
        FanqieBook,
        FanqieJob,
        FanqieJobChapter,
    )
    from src.plugins.yawn_core.yawn_fanqie.provider import (
        BookSummary,
        ChapterContent,
        ChapterRef,
        RankCategory,
    )

    _, enable, _, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    async with chat.factory() as db:
        for model in (FanqieBook, FanqieJob, FanqieJobChapter, BotGroup):
            await db.run_sync(
                lambda session, model=model: model.__table__.create(
                    session.connection(),
                    checkfirst=True,
                )
            )
        db.add(BotGroup(group_id=_GROUP, platform="telegram", platform_id=str(_ROOM)))
        db.add(
            BotGroup(
                group_id=_GROUP - 1, platform="telegram", platform_id=str(_ROOM - 1)
            )
        )
        db.add(
            chat.user(
                user_id=_STORAGE_ID - 1,
                platform_id=str(TELEGRAM_ID + 1),
                platform="telegram",
            )
        )
        await db.commit()

    for option in ("CATALOG", "DOWNLOAD", "GROUP_QUEUE"):
        monkeypatch.setenv(f"FANQIE_TELEGRAM_{option}_ENABLED", "true")
    monkeypatch.setattr(telegram_selection, "_pending", {})
    monkeypatch.setattr(telegram_queue_delivery, "get_bots", lambda: {bot.self_id: bot})
    monkeypatch.setattr(
        bot.adapter, "allows_group_dialogue", lambda _, g: g in {_ROOM, _ROOM - 1}
    )
    member = AsyncMock(return_value=SimpleNamespace(user=SimpleNamespace(is_bot=False)))
    monkeypatch.setattr(telegram_group_member, "current_group_member", member)
    access = AsyncMock(return_value=True)
    for module in (telegram_catalog, state, telegram_queue_delivery):
        monkeypatch.setattr(module, "get_session", chat.factory)
        monkeypatch.setattr(module, "check_feature_permission", access)
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr(state, "_enqueue", enqueue)
    provider = AsyncMock()
    provider.__aenter__.return_value = provider
    provider.search.return_value = [
        BookSummary("100001", "搜索甲"),
        BookSummary("100002", "搜索乙", "作者乙"),
    ]
    provider.list_rank_categories.return_value = {
        "male": [RankCategory("101", "科幻")],
        "female": [RankCategory("102", "幻想")],
    }
    provider.list_rank_books.return_value = [
        BookSummary("100003", "榜单甲", rank=1),
        BookSummary("100004", "榜单乙", rank=2),
    ]
    provider.list_chapters.return_value = [
        ChapterRef("200001", "章节甲", 1),
        ChapterRef("200002", "章节乙", 2),
        ChapterRef("200003", "仅会员", 3, is_locked=True),
    ]
    monkeypatch.setattr(telegram_catalog, "FanqieProvider", lambda _: provider)
    monkeypatch.setattr(state, "FanqieProvider", lambda _: provider)
    monkeypatch.setattr(state, "_data_root", lambda: tmp_path)
    provider.fetch_chapter.side_effect = [
        ChapterContent("200001", "章节甲", "合成正文甲"),
        ChapterContent("200002", "章节乙", "合成正文乙"),
    ]
    h = SimpleNamespace(
        provider=provider,
        enqueue=enqueue,
        access=access,
        member=member,
        uploads=[],
        worker=state._run_job,
        messages=[],
        counter=20,
        dropped=False,
    )

    async def request(_adapter: Any, setup: Any) -> Response:
        if setup.url.path.endswith("/sendDocument"):
            h.uploads.append((setup.data["chat_id"], setup.files[0][1][1]))
            return _success(_message(91, TELEGRAM_ID))
        assert setup.url.path.endswith("/sendMessage")
        dest = int(setup.json["chat_id"])
        h.counter += 1
        result = {
            "message_id": h.counter,
            "date": 1,
            "from": {"id": int(bot.self_id), "is_bot": True, "first_name": "Yawn"},
            "chat": {"id": dest, "type": "supergroup" if dest < 0 else "private"},
            "text": setup.json["text"],
        }
        h.messages.append(result)
        payload = {**result, "text": "different"} if h.dropped else result
        return Response(200, content=json.dumps({"ok": True, "result": payload}))

    monkeypatch.setattr(type(bot.adapter), "request", request)

    async def command(
        text: str,
        quoted: Any = None,
        *,
        room: int = _ROOM,
        actor: int = TELEGRAM_ID,
        forwarded: bool = False,
    ) -> Any:
        h.counter += 1
        update = _update(text, chat_type="supergroup" if room < 0 else "private")
        message = update["message"]
        message["message_id"] = h.counter
        message["chat"]["id"] = room
        message["from"]["id"] = actor
        if quoted:
            message["reply_to_message"] = deepcopy(quoted)
        if forwarded:
            message["forward_date"] = 1
        before = len(h.messages)
        await bot.handle_event(Event.parse_event(update))
        return h.messages[-1] if len(h.messages) != before else None

    async def rows() -> list[Any]:
        async with chat.factory() as db:
            return list((await db.scalars(select(FanqieJob))).all())

    h.command, h.rows = command, rows
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["search", "rank", "private"])
async def test_select_number_then_range_then_confirm_single_public_job(
    library: Any,
    source: str,
) -> None:
    h = library
    room = TELEGRAM_ID if source == "private" else _ROOM

    async def ask(text: str, quote: Any = None) -> Any:
        return await h.command("/番茄小说 " + text, quote, room=room)

    if source == "rank":
        assert "新书榜" in (await ask("榜单"))["text"]
        assert "男频" in (await ask("榜单 新书榜"))["text"]
        assert "科幻" in (await ask("榜单 新书榜 男频"))["text"]
        menu = await ask("榜单 新书榜 男频 科幻")
        h.provider.list_rank_books.assert_awaited_once_with(
            gender="male",
            rank_type="new",
            category_id="101",
        )
        name, book_id = "榜单乙", "100004"
    else:
        menu = await ask("搜索最新 科幻")
        h.provider.search.assert_awaited_once_with("科幻", order="new")
        name, book_id = "搜索乙", "100002"
    assert name in menu["text"] and "选书 1" in menu["text"]
    assert "有效编号" in (await ask("选书 8", menu))["text"]
    h.provider.list_chapters.assert_not_awaited()
    book = await ask("选书 2", menu)
    h.provider.list_chapters.assert_awaited_once_with(book_id)
    assert name in book["text"] and "范围" in book["text"]
    assert "未开放" in (await ask("范围 全书", book))["text"]
    assert "范围必须" in (await ask("范围 2-999", book))["text"]
    preview = await ask("范围 第1章至第2章", book)
    assert name in preview["text"] and "第 1-2 章" in preview["text"]
    assert not await h.rows()
    assert "已创建" in (await ask("确认", preview))["text"]
    assert "重新搜索" in (await ask("确认", preview))["text"]
    (job,) = await h.rows()
    assert (job.start_chapter, job.end_chapter, job.status) == (1, 2, "queued")
    assert job.requester_user_id == _STORAGE_ID and job.telegram_user_id == str(
        TELEGRAM_ID
    )
    assert job.group_id == (_GROUP if room < 0 else None)
    h.enqueue.assert_awaited_once_with(job.id)
    h.provider.fetch_chapter.assert_not_awaited()
    h.provider.resolve_book_reference.assert_not_awaited()
    if source == "rank":
        await h.worker(job.id)
        ((recipient, payload),) = h.uploads
        assert recipient == str(TELEGRAM_ID) and "合成正文乙".encode() in payload
        assert h.messages[-1]["chat"]["id"] == _ROOM
        assert "已私发给请求者" in h.messages[-1]["text"]
        assert [
            (call.args[0], call.kwargs)
            for call in h.provider.fetch_chapter.await_args_list
        ] == [
            (chapter, {"book_id": book_id, "public_page_only": True})
            for chapter in ("200001", "200002")
        ]
    assert all(
        not any(fragment in m["text"] for fragment in ("章节甲", "仅会员", "合成正文"))
        for m in h.messages
    )


@pytest.mark.asyncio
async def test_only_original_current_owner_and_same_bot_receipt_can_progress(
    library: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_fanqie import telegram_selection

    h = library
    command = h.command
    search, choose = "/番茄小说 搜索 科幻", "/番茄小说 选书 1"
    assert "搜索：" in (await command("/番茄小说 https://not-a-book.invalid/"))["text"]
    h.provider.search.assert_not_awaited()
    assert await command(search, forwarded=True) is None
    h.dropped = True
    dropped = await command(search)
    h.dropped = False
    assert "重新搜索" in (await command(choose, dropped))["text"]
    menu = await command(search)
    forged = {**menu, "from": {**menu["from"], "id": 99999}}
    for quote in (None, forged, {**menu, "text": "改过的书单"}):
        assert "重新搜索" in (await command(choose, quote))["text"]
    for options in ({"actor": TELEGRAM_ID + 1}, {"room": _ROOM - 1}):
        assert "重新搜索" in (await command(choose, menu, **options))["text"]
    assert "已退出" in (await command("/番茄小说 取消"))["text"]
    assert "重新搜索" in (await command(choose, menu))["text"]
    renewed = await command(search)
    monkeypatch.setattr(telegram_selection, "monotonic", lambda: 1.0e17)
    assert "重新搜索" in (await command(choose, renewed))["text"]
    h.provider.list_chapters.assert_not_awaited()
    assert not await h.rows()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["changed", "revoke", "locked"])
async def test_recheck_public_directory_and_grant_before_enqueue(
    library: Any,
    reason: str,
) -> None:
    from src.plugins.yawn_core.yawn_fanqie.provider import ChapterRef

    h = library
    menu = await h.command("/番茄小说 搜索最热 猫")
    book = await h.command("/番茄小说 选书 1", menu)
    preview = await h.command("/番茄小说 范围 1-2", book)
    chapters = list(h.provider.list_chapters.return_value)
    if reason == "revoke":

        async def revoked(_: str) -> Any:
            h.access.return_value = False
            return chapters

        h.provider.list_chapters.side_effect = revoked
    else:
        chapters[0] = ChapterRef(
            "200001" if reason == "locked" else "200004",
            "第一章",
            1,
            is_locked=reason == "locked",
        )
        h.provider.list_chapters.return_value = chapters
    result = await h.command("/番茄小说 确认", preview)
    if reason == "revoke":
        assert result is None
    else:
        assert "已变化" in result["text"]
    assert not await h.rows()
    h.enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_rank_full_book_private_delivery(library: Any) -> None:
    h = library
    # This directory has only the two synthetic, explicitly public chapters.
    h.provider.list_chapters.return_value = h.provider.list_chapters.return_value[:2]
    menu = await h.command("/番茄小说 榜单 阅读榜 女频 幻想")
    h.provider.list_rank_books.assert_awaited_once_with(
        gender="female", rank_type="read", category_id="102",
    )
    book = await h.command("/番茄小说 选书 1", menu)
    preview = await h.command("/番茄小说 范围 全书", book)
    assert "第 1-2 章" in preview["text"]
    h.enqueue.assert_not_awaited()
    assert not await h.rows()
    assert "已创建" in (await h.command("/番茄小说 确认", preview))["text"]
    (job,) = await h.rows()
    assert (job.start_chapter, job.end_chapter, job.group_id) == (1, 2, _GROUP)
    h.enqueue.assert_awaited_once_with(job.id)
    await h.worker(job.id)
    ((recipient, payload),) = h.uploads
    assert recipient == str(TELEGRAM_ID)
    for chapter in ("合成正文甲", "合成正文乙"):
        assert chapter.encode() in payload
        assert all(chapter not in row["text"] for row in h.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "canonical", "room"),
    [
        ("100001", "100001", _ROOM),
        ("https://www.fanqienovel.com/page/100001?src=tag", "100001", TELEGRAM_ID),
        (
            "https://fanqienovel.com/reader/200001?src=tag",
            "https://fanqienovel.com/reader/200001",
            _ROOM,
        ),
    ],
)
async def test_official_reference_reuses_guarded_directory(
    library: Any, reference: str, canonical: str, room: int
) -> None:
    h = library
    h.provider.resolve_book_reference.return_value = h.provider.search.return_value[0]
    for bad in (
        "https://fanqienovel.com.example.org/page/100001",
        "https://fanqienovel.com/reader/../100001",
        "https://example.org/page/100001",
    ):
        assert "搜索：" in (await h.command("/番茄小说 " + bad, room=room))["text"]
    book = await h.command("/番茄下载 " + reference, room=room)
    assert "搜索甲" in book["text"] and "范围" in book["text"]
    h.provider.resolve_book_reference.assert_awaited_once_with(canonical)
    h.provider.list_chapters.assert_awaited_once_with("100001")
    h.provider.search.assert_not_awaited()
    refusal = await h.command("/番茄小说 范围 全书", book, room=room)
    assert "未开放" in refusal["text"]
    preview = await h.command("/番茄小说 范围 1-2", book, room=room)
    assert not await h.rows()
    assert "已创建" in (await h.command("/番茄小说 确认", preview, room=room))["text"]
    (job,) = await h.rows()
    assert (job.start_chapter, job.end_chapter) == (1, 2)
    h.enqueue.assert_awaited_once_with(job.id)
    h.provider.fetch_chapter.assert_not_awaited()
