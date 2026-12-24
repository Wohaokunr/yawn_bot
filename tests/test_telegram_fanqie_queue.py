"""The original Fanqie worker preserves Telegram delivery and file isolation."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect
from test_telegram_media_upload import _message, _success
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]

_GROUP_ID = -10011
_GROUP_KEY = -87
_FOREIGN_GROUP_KEY = -88


@pytest.mark.asyncio
@pytest.mark.parametrize("group_run", [False, True])
async def test_original_worker_sends_public_txt_to_only_bound_telegram_user(  # noqa: C901, PLR0915 - full worker and platform separation proof
    pilot: Any,
    chat: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    group_run: bool,
) -> None:
    import asyncio

    import nonebot
    from nonebot.adapters.telegram.event import Event
    from sqlalchemy import select

    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.platform import runtime as platform_runtime
    from src.plugins.yawn_core.webui import fanqie as web
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        member as telegram_group_member,
    )
    from src.plugins.yawn_core.yawn_fanqie import state
    from src.plugins.yawn_core.yawn_fanqie import telegram_catalog as catalog
    from src.plugins.yawn_core.yawn_fanqie import (
        telegram_queue_command as queue_command,
    )
    from src.plugins.yawn_core.yawn_fanqie import telegram_queue_delivery as delivery
    from src.plugins.yawn_core.yawn_fanqie.models import (
        FanqieBook,
        FanqieJob,
        FanqieJobChapter,
    )
    from src.plugins.yawn_core.yawn_fanqie.provider import (
        BookSummary,
        ChapterContent,
        ChapterRef,
    )

    _, enable, _, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    async with chat.factory() as db:
        for model in (FanqieBook, FanqieJob, FanqieJobChapter, BotGroup):
            await db.run_sync(
                lambda session, model=model: model.__table__.create(
                    session.connection(),
                    checkfirst=True,
                )
            )
        if group_run:
            db.add(
                BotGroup(
                    group_id=_GROUP_KEY, platform="telegram", platform_id=str(_GROUP_ID)
                )
            )
        await db.commit()
    monkeypatch.setattr(
        platform_runtime, "active_platforms", lambda: ["qq", "telegram"]
    )
    monkeypatch.setenv("FANQIE_TELEGRAM_CATALOG_ENABLED", "true")
    monkeypatch.setenv("FANQIE_TELEGRAM_DOWNLOAD_ENABLED", "true")
    monkeypatch.setattr(state, "get_session", chat.factory)
    monkeypatch.setattr(state, "_enqueue", AsyncMock(return_value=True))
    monkeypatch.setattr(state, "_data_root", lambda: tmp_path)
    monkeypatch.setattr(state, "check_feature_permission", AsyncMock(return_value=True))
    monkeypatch.setattr(
        delivery, "check_feature_permission", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(delivery, "get_session", chat.factory)
    monkeypatch.setattr(delivery, "get_bots", lambda: {bot.self_id: bot})

    def incorrect_platform() -> None:
        pytest.fail("Telegram task attempted QQ delivery")

    monkeypatch.setattr(state, "get_bot", incorrect_platform)
    provider = AsyncMock()
    provider.__aenter__.return_value = provider
    provider.fetch_chapter.return_value = ChapterContent("100001", "第一章", "合成正文")
    monkeypatch.setattr(state, "FanqieProvider", lambda _settings: provider)
    requests = []
    replies = []
    monkeypatch.setattr(catalog, "get_session", chat.factory)
    monkeypatch.setattr(
        catalog, "check_feature_permission", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(queue_command, "get_session", chat.factory)
    monkeypatch.setattr(queue_command, "_deletions", {})

    async def request(_adapter: Any, setup: Any) -> Any:
        if setup.url.path.endswith("/sendMessage"):
            replies.append(setup.json["text"])
        else:
            requests.append(setup)
        return _success(_message(91, TELEGRAM_ID))

    monkeypatch.setattr(type(bot.adapter), "request", request)
    book = BookSummary("12345678", "猫的书")
    chapters = [ChapterRef("100001", "第一章", 1)]
    target = delivery.TelegramQueueTarget(bot.self_id, str(TELEGRAM_ID))
    wrong = delivery.TelegramQueueTarget(bot.self_id, str(TELEGRAM_ID + 1))
    assert (
        await state.submit_job(
            _STORAGE_ID, None, book, chapters, 1, 1, telegram_target=wrong
        )
    )[0] is None
    group_posts = []

    async def send_group_notice(_bot: Any, **kwargs: Any) -> int:
        assert await kwargs["before_attempt"]()
        group_posts.append((kwargs["chat_id"], kwargs["text"]))
        return 24

    if group_run:
        monkeypatch.setenv("FANQIE_TELEGRAM_GROUP_QUEUE_ENABLED", "true")
        monkeypatch.setattr(
            bot.adapter, "allows_group_dialogue", lambda _b, g: g == _GROUP_ID
        )
        member = AsyncMock(
            return_value=SimpleNamespace(user=SimpleNamespace(is_bot=False))
        )
        monkeypatch.setattr(telegram_group_member, "current_group_member", member)
        monkeypatch.setattr(
            bot.adapter, "send_guarded_group_agent_text", send_group_notice
        )
        monkeypatch.setattr(catalog, "get_session", chat.factory)
        monkeypatch.setattr(queue_command, "get_session", chat.factory)
        provider.resolve_book_reference.return_value = book
        provider.list_chapters.return_value = chapters
        monkeypatch.setattr(queue_command, "FanqieProvider", lambda _settings: provider)
        event = Event.parse_event(
            _update("/番茄小说 排队 12345678 1-1", chat_type="supergroup"),
        )
        await catalog._handle_group(event, bot)
        async with chat.factory() as db:
            job = await db.scalar(select(FanqieJob))
            assert job is not None and job.group_id == _GROUP_KEY
            job_id = job.id
        assert group_posts == [
            (
                _GROUP_ID,
                f"已创建番茄任务 #{job_id}。用 /番茄小说 任务 {job_id} 查看进度。",
            ),
        ]
    else:
        job_id, error = await state.submit_job(
            _STORAGE_ID, None, book, chapters, 1, 1, telegram_target=target
        )
        assert job_id is not None and not error

    async def dispatch(text: str) -> str:
        if group_run:
            event = Event.parse_event(_update(text, chat_type="supergroup"))
            await catalog._handle_group(event, bot)
            return group_posts[-1][1]
        await bot.handle_event(Event.parse_event(_update(text)))
        return replies[-1]

    assert f"#{job_id}" in await dispatch("/番茄任务")
    assert "请先取消" in await dispatch(f"/番茄任务 {job_id} 删除")
    assert "取消请求" in await dispatch(f"/番茄任务 {job_id} 取消")
    assert "已取消" in await dispatch(f"/番茄小说 任务 {job_id}")
    assert "没有找到" in await queue_command._status(
        job_id, wrong, _STORAGE_ID, _GROUP_KEY if group_run else None
    )
    assert "重新排队" in await dispatch(f"/番茄任务 {job_id} 重试")
    await state._run_job(job_id)
    qq_id, _ = await state.submit_job(110001, None, book, chapters, 1, 1)
    monkeypatch.setattr(web, "get_session", chat.factory)
    tg_rows = await web.list_fanqie_jobs(None, 1, 20, "all", "", "telegram")  # pyright: ignore[reportArgumentType]
    qq_rows = await web.list_fanqie_jobs(None, 1, 20, "all", "", "qq")  # pyright: ignore[reportArgumentType]
    assert [(row["id"], row["platform"]) for row in tg_rows["data"]] == [
        (job_id, "telegram")
    ]
    assert [(row["id"], row["platform"]) for row in qq_rows["data"]] == [(qq_id, "qq")]

    if group_run:
        assert group_posts[-1] == (
            _GROUP_ID,
            f"番茄任务 #{job_id} 已完成，成品已私发给请求者。",
        )
        assert "成品已发送" in await queue_command._status(
            job_id, target, _STORAGE_ID, _GROUP_KEY
        )
        assert "没有找到" in await queue_command._status(
            job_id, target, _STORAGE_ID, _FOREIGN_GROUP_KEY
        )
        posts_before = list(group_posts)
        monkeypatch.setenv("FANQIE_TELEGRAM_GROUP_QUEUE_ENABLED", "false")
        await delivery.notify_telegram_queue_room(target, _GROUP_KEY, job_id)
        assert group_posts == posts_before

    provider.fetch_chapter.assert_awaited_once_with(
        "100001", book_id="12345678", public_page_only=True
    )
    (out,) = requests
    assert out.url.path.endswith("/sendDocument") and out.data["chat_id"] == str(
        TELEGRAM_ID
    )
    assert b"12345678" not in out.files[0][1][1]
    async with chat.factory() as db:
        job = await db.get(FanqieJob, job_id)
        assert (
            job is not None and job.status == "completed" and job.send_status == "sent"
        )
        assert job.output_path
        output = Path(job.output_path)
        assert output.parent == tmp_path / "telegram" / str(job_id)

    monkeypatch.setenv("FANQIE_TELEGRAM_GROUP_QUEUE_ENABLED", "true")
    listed = await dispatch("/番茄任务")
    assert f"#{job_id}" in listed and f"#{qq_id}" not in listed
    assert "合成正文" not in listed and "猫的书" not in listed
    assert "没有找到" in await dispatch(f"/番茄任务 {qq_id} 取消")
    assert "已私发" in await dispatch(f"/番茄任务 {job_id} 发送")
    _, resend = requests
    assert resend.data["chat_id"] == str(TELEGRAM_ID)
    preview = await dispatch(f"/番茄任务 {job_id} 删除")
    confirm = preview.split("发送：", 1)[1]
    assert await asyncio.to_thread(output.is_file) and "已失效" in await dispatch(
        confirm[:-1] + ("a" if confirm[-1] != "a" else "b")
    )
    async with chat.factory() as db:
        current = await db.get(FanqieJob, job_id)
        assert current
        current.send_error = "internal/private/path"
        await db.commit()
    assert "已失效" in await dispatch(confirm)
    assert "internal/private/path" not in await dispatch(f"/番茄任务 {job_id}")
    renewed = await dispatch(f"/番茄任务 {job_id} 删除")
    assert "已删除" in await dispatch(renewed.split("发送：", 1)[1])
    assert "没有找到" in await dispatch(renewed.split("发送：", 1)[1])
    assert not await asyncio.to_thread(output.exists)
    async with chat.factory() as db:
        assert await db.get(FanqieJob, job_id) is None
        assert await db.get(FanqieJob, qq_id) is not None


def test_fanqie_telegram_migration_keeps_qq_and_guards_rollback() -> None:
    path = next(
        (
            Path(__file__).resolve().parents[1] / "data/nonebot_plugin_orm/migrations"
        ).rglob("61c623e8d5c1_*.py")
    )
    spec = importlib.util.spec_from_file_location("fanqie_telegram_probe", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    table = "yawn_fanqie_fanqiejob"
    with engine.begin() as c, Operations.context(MigrationContext.configure(c)):
        c.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
        c.exec_driver_sql(f"INSERT INTO {table} VALUES (47)")
        migration.upgrade()
        assert list(c.exec_driver_sql(f"SELECT * FROM {table}")) == [(47, None, None)]
        migration.downgrade()
        assert [col["name"] for col in inspect(c).get_columns(table)] == ["id"]
        migration.upgrade()
        c.exec_driver_sql(f"INSERT INTO {table} VALUES (48, '12', '100')")
        with pytest.raises(RuntimeError, match="当作 QQ"):
            migration.downgrade()
    engine.dispose()
