"""The original Fanqie worker preserves Telegram delivery and file isolation."""

import importlib.util
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect
from test_telegram_media_upload import _message, _success
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_original_worker_sends_public_txt_to_only_bound_telegram_user(  # noqa: PLR0915 - full worker and platform separation proof
    pilot: Any, chat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.webui import fanqie as web
    from src.plugins.yawn_core.yawn_fanqie import state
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
    await enable()
    async with chat.factory() as db:
        for model in (FanqieBook, FanqieJob, FanqieJobChapter):
            await db.run_sync(
                lambda session, model=model: model.__table__.create(
                    session.connection()
                )
            )
        await db.commit()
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

    async def request(_adapter: Any, setup: Any) -> Any:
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
    job_id, error = await state.submit_job(
        _STORAGE_ID, None, book, chapters, 1, 1, telegram_target=target
    )
    assert job_id is not None and not error
    await state._run_job(job_id)
    qq_id, _ = await state.submit_job(110001, None, book, chapters, 1, 1)
    monkeypatch.setattr(web, "get_session", chat.factory)
    tg_rows = await web.list_fanqie_jobs(None, 1, 20, "all", "", "telegram")  # pyright: ignore[reportArgumentType]
    qq_rows = await web.list_fanqie_jobs(None, 1, 20, "all", "", "qq")  # pyright: ignore[reportArgumentType]
    assert [(row["id"], row["platform"]) for row in tg_rows["data"]] == [
        (job_id, "telegram")
    ]
    assert [(row["id"], row["platform"]) for row in qq_rows["data"]] == [(qq_id, "qq")]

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
        assert Path(job.output_path).parent == tmp_path / "telegram" / str(job_id)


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
