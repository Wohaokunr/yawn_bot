"""Bot provenance, owner opt-in and durable forget filters through Telegram."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select
from test_telegram_private_personal_tools import _client, _db_tables
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_scoped_quote_recall_confirmation_and_prevention(  # noqa: PLR0915
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.personal import (
        personal_fact_scope,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.private import memory as private_memory

    await _db_tables(chat, AgentMemory)
    matcher, ask, _ = await _client(pilot, chat, monkeypatch, tmp_path)
    _, _, sent, bot = pilot
    uid, scope = _STORAGE_ID, personal_fact_scope(int(bot.self_id))
    now = now_beijing()
    seq = 50

    async def invoke(text: str, quote: dict[str, Any] | None = None) -> dict[str, Any]:
        nonlocal seq
        seq += 1
        raw = _update(text)
        raw["message"]["message_id"] = seq
        if quote:
            raw["message"]["reply_to_message"] = deepcopy(quote)
        before = len(sent)
        await bot.adapter._Adapter__handle_update(bot, raw)
        assert len(sent) == before + 1
        reply = _update(sent[-1]["text"])["message"]
        reply["message_id"] = len(sent)
        reply["from"].update(id=int(bot.self_id), is_bot=True)
        return reply

    async def remember(text: str, *, source: str = "agent") -> dict[str, Any]:
        async with chat.factory() as db:
            result = await private_memory.remember(
                db,
                uid,
                "hobby",
                text,
                now=now_beijing(),
                source=source,
                memory_scope=scope,
            )
            await db.commit()
            return result

    try:
        async with chat.factory() as db:
            for user, partition, value, kind in [
                (uid, personal_fact_scope(13), "围棋别的机器人", "agent"),
                (uid - 1, scope, "围棋别的成员", "agent"),
                (uid, private_memory.PRIVATE_SCOPE, "围棋其他平台", "agent"),
                (uid, scope, "围棋管理资料", "manual"),
            ]:
                await private_memory.remember(
                    db,
                    user,
                    "skill",
                    value,
                    now=now,
                    source=kind,
                    memory_scope=partition,
                )
            await db.commit()
        await remember("围棋、书法")
        assert "已保存" in (await invoke("/记住 围棋本地命令"))["text"]
        source = _update("围棋原文记录")["message"]
        for mutation in (
            {"from": {"id": TELEGRAM_ID + 1, "first_name": "other", "is_bot": False}},
            {"forward_date": 1},
            {"edit_date": 1},
            {"has_protected_content": True},
        ):
            response = await invoke("/授权记忆原文", {**source, **mutation})
            assert "请直接回复" in response["text"]
        assert "已授权" in (await invoke("/授权记忆原文", source))["text"]
        assert "不重复" in (await invoke("/授权记忆原文", source))["text"]
        search = "回忆我的私聊资料：围棋"
        args = {"where": "private_chat", "query": "围棋"}
        assert not (await ask(search, "recall", {**args, "query": "书法"}))["ok"]
        results = (await ask(search, "recall", args))["result"]
        assert "围棋原文记录" in str(results["in_private_chat"])
        assert "围棋" in str(results["remembered"]) and "本地命令" not in str(results)
        local = (await invoke("/查我的记忆 私聊 围棋"))["text"]
        assert "本地命令" in local and "围棋原文记录" in local
        assert (
            "其他平台" not in local and "别的" not in local and "管理资料" not in local
        )
        preview = await invoke("/预览忘记 私聊 围棋")
        assert "涉及 3 条" in preview["text"]
        forged = deepcopy(preview)
        forged["from"]["id"] += 1
        assert "未删除" in (await invoke("/确认忘记", forged))["text"]
        assert (
            "未删除" in (await invoke("/确认忘记", {**preview, "text": "变化"}))["text"]
        )
        await remember("绘画")
        assert "重新" in (await invoke("/确认忘记", preview))["text"]
        assert "围棋" in (await invoke("/查我的记忆 私聊 围棋"))["text"]
        preview = await invoke("/预览忘记 私聊 围棋")
        assert "已处理 3 条" in (await invoke("/确认忘记", preview))["text"]
        assert "未删除" in (await invoke("/确认忘记", preview))["text"]
        assert "未找到" in (await invoke("/查我的记忆 私聊 围棋"))["text"]
        assert "书法" in (await invoke("/查我的记忆 私聊 书法"))["text"]
        assert not (await ask(search, "recall", args))["result"]["found"]
        assert (await remember("围棋", source="auto"))["suppressed"]
        assert "围棋" in (await remember("围棋"))["content"]
        assert not (await remember("围棋", source="auto")).get("suppressed")
        quoted_only = _update("网球运动")["message"]
        assert "已授权" in (await invoke("/授权记忆原文", quoted_only))["text"]
        preview = await invoke("/预览忘记 私聊 网球")
        assert "已处理 1 条" in (await invoke("/确认忘记", preview))["text"]
        assert (await remember("网球", source="auto"))["suppressed"]
        async with chat.factory() as db:
            remaining = set((await db.scalars(select(AgentMemory.content))).all())
            assert {
                "围棋其他平台",
                "围棋别的机器人",
                "围棋管理资料",
                "围棋别的成员",
            } <= remaining
    finally:
        matcher.destroy()
