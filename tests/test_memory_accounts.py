"""Exercise binding and a real Telegram private turn against isolated SQLite."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from test_telegram_private_personal_tools import _client, _db_tables
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_verified_link_resolves_only_personal_facts_on_live_turn(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
    from src.plugins.yawn_core.data_models.memory_account import MemoryAccount
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.memory import account_binding as binding
    from src.plugins.yawn_core.yawn_agent.memory import link as memory_link
    from src.plugins.yawn_core.yawn_agent.private import memory as private_memory

    monkeypatch.setenv("PRIVATE_AGENT_DATA_DIR", str(tmp_path / "qq"))
    memory_link.reset()
    monkeypatch.setattr(binding, "_pending", {})
    await _db_tables(chat, AgentMemory, MemoryAccount)
    matcher, ask, captured = await _client(pilot, chat, monkeypatch, tmp_path)
    _, _, sent, bot = pilot
    enrollment = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT", enrollment)
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_MEMORY_ROOT", str(tmp_path))
    now = now_beijing()
    qq = binding.Owner.qq(TELEGRAM_ID)
    tg = binding.Owner.telegram(_STORAGE_ID, str(TELEGRAM_ID), int(bot.self_id))

    async def telegram(text: str, *, reply: bool = False) -> str:
        raw = _update(text)
        raw["message"]["message_id"] = len(sent) + 300
        if reply:
            quote = _update(sent[-1]["text"])["message"]
            quote["message_id"] = len(sent)
            quote["from"].update(id=int(bot.self_id), is_bot=True)
            raw["message"]["reply_to_message"] = quote
        before = len(sent)
        await bot.adapter._Adapter__handle_update(bot, raw)
        assert len(sent) == before + 1
        return sent[-1]["text"]

    async def view(owner: binding.Owner) -> str:
        async with chat.factory() as db:
            rows = await private_memory.person_facts(
                db, owner.user_id, now=now, memory_scope=owner.scope
            )
            return json.dumps(rows, ensure_ascii=False)

    try:
        async with chat.factory() as db:
            if await db.get(chat.user, qq.user_id) is None:
                db.add(chat.user(user_id=qq.user_id))
                await db.flush()
            await private_memory.remember(
                db, qq.user_id, "hobby", "拉大提琴、羽毛球", now=now
            )
            await private_memory.remember(
                db, qq.user_id, "skill", "仅自动提取", now=now, source="auto"
            )
            await private_memory.remember(
                db, tg.user_id, "hobby", "陶艺", now=now, memory_scope=tg.scope
            )
            await private_memory.remember(
                db,
                tg.user_id,
                "skill",
                "另一个机器人",
                now=now,
                memory_scope=binding.personal_fact_scope(99),
            )
            await db.commit()
            first = await binding.handle_binding(db, qq, "/绑定账号")
            code = first.split()[-1]
            assert code.startswith("ybm_") and code not in str(binding._pending)
        assert "陶艺" not in await view(qq)
        assert "拉大提琴" not in await view(tg)
        confirmation = (await telegram(f"/绑定账号 {code}")).split()[-1]
        assert confirmation.startswith("ybm_") and confirmation != code
        assert "未通过" in await telegram(f"/绑定账号 {code}")
        assert "陶艺" not in await view(qq)
        assert "未通过" in await telegram(f"/确认绑定 {confirmation}")
        async with chat.factory() as db:
            command = f"/确认绑定 {confirmation}"
            assert "已绑定" in await binding.handle_binding(db, qq, command)
            assert "未通过" in await binding.handle_binding(db, qq, command)
            ids = await db.scalars(select(MemoryAccount.user_id))
            assert set(ids) == {qq.user_id, tg.user_id}
        assert "已关联" in await telegram("/绑定状态")
        assert "关联账号" in await telegram("/查我的记忆 私聊 拉大提琴")
        assert "陶艺" in await view(qq)
        assert "另一个机器人" not in await view(qq)
        assert "拉大提琴" in await view(tg)
        assert "仅自动提取" not in await view(tg)
        await ask("最近呢", "list_commands", {"scene": "private"})
        prompt = json.dumps(captured["initial"], ensure_ascii=False)
        assert "拉大提琴" in prompt and "陶艺" in prompt
        assert "ybm_" not in prompt and "另一个机器人" not in prompt
        monkeypatch.delenv("YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT")
        assert "陶艺" not in await view(qq)
        async with chat.factory() as db:
            suspended = await binding.handle_binding(db, qq, "/绑定状态")
            assert "已暂停" in suspended and tg.label() not in suspended
        monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT", enrollment)
        async with chat.factory() as db:
            await private_memory.forget_person(
                db, qq.user_id, now=now, key="hobby", keyword="陶艺"
            )
            await db.commit()
        assert "陶艺" not in await view(tg)
        assert "关联账号" in await telegram("/预览忘记 私聊 羽毛球")
        assert "已处理 1 条" in await telegram("/确认忘记", reply=True)
        assert "羽毛球" not in await view(qq)
        assert "已解除" in await telegram("/解除绑定")
        assert "拉大提琴" not in await view(tg)
        assert "拉大提琴" in await view(qq)
        async with chat.factory() as db:
            assert not (await db.scalars(select(MemoryAccount))).all()
    finally:
        matcher.destroy()
        memory_link.reset()


@pytest.mark.asyncio
async def test_binding_expiration_and_cancellation(
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from nonebot.exception import FinishedException, NoLogException
    from test_private_agent import _private_event

    from src.plugins.yawn_core.data_models.memory_account import MemoryAccount
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.qq import commands
    from src.plugins.yawn_core.yawn_agent.memory import account_binding as binding

    await _db_tables(chat, MemoryAccount)
    monkeypatch.setattr(binding, "_pending", {})
    _, enable, _, _ = pilot
    await enable()
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_MEMORY_ROOT", str(tmp_path))
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT", f"12:{TELEGRAM_ID}:{_STORAGE_ID}"
    )
    owner = binding.Owner.qq(77)
    peer = binding.Owner.telegram(_STORAGE_ID, str(TELEGRAM_ID), 12)
    async with chat.factory() as db:
        db.add(chat.user(user_id=owner.user_id))
        await db.commit()
        code = (await binding.handle_binding(db, owner, "/绑定账号")).split()[-1]
        assert "未通过" in await binding.handle_binding(db, owner, f"/绑定账号 {code}")
        assert "已取消" in await binding.handle_binding(db, owner, "/解除绑定")
        assert not binding._pending
        monkeypatch.setattr(binding, "_TTL", -1)
        code = (await binding.handle_binding(db, owner, "/绑定账号")).split()[-1]
        assert "未通过" in await binding.handle_binding(db, peer, f"/绑定账号 {code}")
        assert not await binding.linked_owners(db, peer.user_id, peer.scope)
        monkeypatch.setattr(binding, "_TTL", 300)
        code = (await binding.handle_binding(db, peer, "/绑定账号")).split()[-1]
        command = f"/绑定账号 {code}"
        finish = AsyncMock(side_effect=FinishedException)
        monkeypatch.setattr(commands._binding, "finish", finish)

        async def qq_command(text: str, sub_type: str = "friend") -> str:
            event = _private_event(text, user_id=owner.user_id, sub_type=sub_type)
            assert commands._binding_event(event)
            with pytest.raises(NoLogException):
                event.get_log_string()
            with pytest.raises(FinishedException):
                await commands.handle_account_binding(event, db)
            return finish.await_args.args[0]

        assert "好友私聊" in await qq_command(command, "group")
        assert "请单独发送" in await qq_command(f"误发 {code}")
        second = (await qq_command(command)).split()[-1]
        assert "已绑定" in await binding.handle_binding(db, peer, f"/确认绑定 {second}")
        assert [peer] == await binding.linked_owners(db, owner.user_id, owner.scope)
        db.add(chat.feature(user_id=owner.user_id, feature="ai_chat", enabled=False))
        await db.commit()
        assert not await binding.linked_owners(db, peer.user_id, peer.scope)
        assert "已解除" in await qq_command("/解除绑定")
        assert "没有绑定" in await qq_command("/绑定状态")


def test_verification_codes_stay_out_of_quotes_groups_and_logs() -> None:
    from test_private_agent import _private_event

    from src.plugins.yawn_core.yawn_agent.adapters.qq import commands
    from src.yawn_telegram_adapter import (
        _contains_web_code,
        _private_command_description,
    )

    assert not commands._binding_event(_private_event("你好"))
    text = "/绑定账号 ybm_" + "a" * 24
    private = _update(text)
    assert not _contains_web_code(private)
    assert "ybm_" not in str(_private_command_description(private))
    quote = _update("这是什么")
    quote["message"]["reply_to_message"] = private["message"]
    assert _contains_web_code(quote)
    private["message"]["chat"]["type"] = "supergroup"
    assert _contains_web_code(private)


def test_migration_never_links_by_number_or_drops_an_active_binding() -> None:
    import runpy

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = runpy.run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "data/nonebot_plugin_orm/migrations/yawn_core"
            / "ab74c1629f83_memory_account.py"
        )
    )
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        sql = conn.exec_driver_sql
        sql("PRAGMA foreign_keys=ON")
        sql("CREATE TABLE yawn_core_botuser (user_id INTEGER PRIMARY KEY)")
        sql("INSERT INTO yawn_core_botuser VALUES(21),(-21),(22)")
        migration["upgrade"]()
        assert not sql("SELECT * FROM yawn_core_memoryaccount").all()
        insert = (
            "INSERT INTO yawn_core_memoryaccount VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)"
        )
        sql(insert, (21, "person", "qq", "21", "private"))
        sql(insert, (-21, "person", "telegram", "21", "ta00000000000001"))
        with pytest.raises(sa.exc.IntegrityError):
            sql(insert, (22, "person", "qq", "22", "private"))
        with pytest.raises(RuntimeError, match="解除绑定"):
            migration["downgrade"]()
        sql("DELETE FROM yawn_core_botuser WHERE user_id IN (21,-21)")
        migration["downgrade"]()
        assert sql("SELECT * FROM yawn_core_botuser").all() == [(22,)]
        assert not sa.inspect(conn).has_table("yawn_core_memoryaccount")
    engine.dispose()
