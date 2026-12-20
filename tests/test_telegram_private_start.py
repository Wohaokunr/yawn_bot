"""Synthetic updates drive the real private-entry route and persisted admission."""

from importlib.util import module_from_spec, spec_from_file_location
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from nonebot.adapters.telegram.event import Event
from sqlalchemy import create_engine, inspect, text
from test_telegram_ai_chat import chat
from test_telegram_private_transport import ROOT, TELEGRAM_ID, _update

__all__ = ["chat"]


def _blocked(bot_id: int, at: int) -> dict[str, Any]:
    member = {"id": bot_id, "is_bot": True, "first_name": "Bot"}
    return {
        "update_id": at,
        "my_chat_member": {
            "chat": {"id": TELEGRAM_ID, "type": "private"},
            "from": {"id": TELEGRAM_ID, "is_bot": False, "first_name": "Alice"},
            "date": at,
            "old_chat_member": {"status": "member", "user": member},
            "new_chat_member": {"status": "kicked", "user": member, "until_date": 0},
        },
    }


@pytest.mark.asyncio
async def test_start_block_restart_and_admin_revoke_use_exact_private_route(
    chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.data_models.telegram_private_access import (
        TelegramPrivateAccess,
    )
    from src.plugins.yawn_core.webui import telegram_private_access as admin
    from src.plugins.yawn_core.webui.auth import Session

    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START", "1")
    monkeypatch.setattr(admin, "get_session", chat.factory)
    async with chat.factory() as db:
        await db.run_sync(
            lambda session: TelegramPrivateAccess.__table__.create(session.connection())
        )
        await db.commit()

    async def ask(word: str, at: int) -> str:
        update = _update(word)
        update["message"]["date"] = at
        chat.sent.clear()
        await chat.bot.handle_event(Event.parse_event(update))
        (reply,) = chat.sent
        return reply

    assert "先发送 /start" in await ask("/yawn_ping 查询", 1)
    assert "已开通" in await ask("/start", 2)
    assert await ask("/yawn_ping 查询", 3) == "查询"

    bot_id = int(chat.bot.self_id)
    await chat.bot.handle_event(Event.parse_event(_blocked(bot_id, 5)))
    assert "先发送 /start" in await ask("/yawn_ping 查询", 6)
    assert "暂未开通" in await ask("/start", 4)
    assert "已开通" in await ask("/start", 7)
    assert await ask("/yawn_ping 查询", 8) == "查询"

    operator = Session("admin", "csrf", 0, 1, "admin")
    listing = await admin.list_telegram_private_access(operator)
    (row,) = listing["data"]["items"]
    assert row["botId"] == str(bot_id) and row["active"]
    assert not row["enrolled"] and not listing["data"]["webLogin"]
    wrong_user = await admin.list_telegram_private_access(
        operator, directory_id=TELEGRAM_ID
    )
    assert not wrong_user["data"]["items"]
    await admin.set_telegram_private_access(
        bot_id, TELEGRAM_ID, admin.TelegramPrivateAccessPatch(revoked=True), operator
    )
    assert "暂未开通" in await ask("/start", 9)
    assert "先发送 /start" in await ask("/yawn_ping 查询", 10)
    monkeypatch.delenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START")
    assert await ask("/yawn_ping 保持原行为", 11) == "保持原行为"


def test_telegram_access_migration_round_trip_and_preserves_admission() -> None:
    path = (
        ROOT
        / "data/nonebot_plugin_orm/migrations/yawn_core"
        / "43fc2a709d15_telegram_private_access.py"
    )
    spec = spec_from_file_location("telegram_access_migration_test", path)
    assert spec is not None and spec.loader is not None
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as db, Operations.context(MigrationContext.configure(db)):
        table = "yawn_core_telegramprivateaccess"
        migration.upgrade()
        assert inspect(db).has_table(table)
        migration.downgrade()
        assert not inspect(db).has_table(table)
        migration.upgrade()
        db.execute(
            text(f"INSERT INTO {table} (bot_id,user_id) VALUES (:bot,:user)"),
            {"bot": 600, "user": TELEGRAM_ID},
        )
        with pytest.raises(RuntimeError, match="避免回退时丢失授权状态"):
            migration.downgrade()
        assert db.scalar(text(f"SELECT user_id FROM {table}")) == TELEGRAM_ID
    engine.dispose()
