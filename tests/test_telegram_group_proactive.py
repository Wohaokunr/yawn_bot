"""Exercise original group participation with scoped data and native send."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from sqlalchemy import select
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import GROUP_ID, _bot, _group_update
from test_telegram_private_transport import core, request_adapter

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "sent",
        "off",
        "withdrawn",
        "inactive",
        "newer",
        "quota",
        "model_wait",
        "followup",
        "followup_off",
    ],
)
async def test_actual_group_matcher_reuses_active_participation(  # noqa: C901, PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        proactive as telegram_group_proactive,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.group import (
        conversation,
        proactive,
        proactive_policy,
    )
    from src.plugins.yawn_core.yawn_agent.group.participation import pause
    from src.plugins.yawn_core.yawn_agent.group.participation.timing import Pace

    _, db, models, _ = capture_db
    adapter, bot = _bot()
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_CONTEXT", "1")
    monkeypatch.setenv(
        "TELEGRAM_GROUP_AGENT_ACTIVE_INTERJECTION", "0" if scenario == "off" else "1"
    )
    followup = scenario.startswith("followup")
    monkeypatch.setenv(
        "TELEGRAM_GROUP_AGENT_SHORT_CONVERSATION", "1" if followup else "0"
    )
    monkeypatch.setattr(conversation, "CONVERSATION_DIRECT_QUIET_SECONDS", 0.01)
    monkeypatch.setattr(pause, "_probes", OrderedDict())
    monkeypatch.setattr(pause, "MIN_PAUSE", 0)
    monkeypatch.setattr(Pace, "pause", property(lambda _self: 0.0))
    monkeypatch.setattr(proactive_policy, "episode_roll", lambda *_: 0.0)

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    monkeypatch.setattr(telegram_group_proactive, "get_session", session)
    cfg = await db.get(models["GroupAgentConfig"], -8)
    assert cfg is not None
    cfg.proactive_enabled = True
    cfg.proactive_active_enabled = True
    cfg.proactive_active_probability = 1
    cfg.daily_limit = 8
    cfg.short_conversation_enabled = followup
    now = now_beijing()
    template = {
        "bot_id": -4,
        "group_id": -8,
        "user_id": -5,
        "received_at": now - timedelta(seconds=45),
        "expires_at": now + timedelta(days=1),
    }
    msg = models["GroupAgentMessage"]
    count = 1 if scenario == "inactive" else 8
    db.add_all(
        [
            msg(**template, message_id=i, normalized_text=f"围棋讨论 {i}")
            for i in range(1, count + 1)
        ]
        + [
            msg(
                **{**template, "group_id": GROUP_ID},
                message_id=14,
                normalized_text="QQ隔离",
            ),
            msg(
                **{**template, "bot_id": -84},
                message_id=15,
                normalized_text="他Bot隔离",
            ),
        ]
    )
    await db.commit()

    prompts, delivered = [], []
    followup_sent = asyncio.Event()

    async def complete(messages: Any, **_: Any) -> str:
        combined = json.dumps(messages, ensure_ascii=False)
        assert ("第一手放哪里" if prompts else "刚讲到残局") in combined
        assert "围棋讨论" in combined
        assert "当前是 Telegram 群" in combined
        assert "QQ 原生表达" not in combined
        assert "QQ隔离" not in combined and "他Bot隔离" not in combined
        is_followup = bool(prompts)
        prompts.append(combined)
        if is_followup:
            if scenario == "followup_off":
                monkeypatch.setenv("TELEGRAM_GROUP_AGENT_SHORT_CONVERSATION", "0")
            followup_sent.set()
            return '{"action":"speak","text":"我会先从角落试一手。"}'
        if scenario == "withdrawn":
            monkeypatch.setenv("TELEGRAM_GROUP_AGENT_ACTIVE_INTERJECTION", "0")
        if scenario == "newer":
            db.add(
                msg(
                    **{**template, "received_at": now_beijing()},
                    message_id=31,
                    normalized_text="我已经答过了",
                )
            )
            await db.commit()
        if scenario == "quota":
            cfg.daily_limit = 0
            await db.commit()
        if scenario == "model_wait":
            return '{"action":"wait","reason":"先听他们说完"}'
        return '{"action":"speak","text":"这盘残局可以先看劫争。"}'

    async def request(req: Request) -> Response:
        assert req.url.path.endswith("/sendMessage")
        assert req.json is not None and req.json["chat_id"] == str(GROUP_ID)
        delivered.append(req.json["text"])
        result = _group_update("这盘残局可以先看劫争。")["message"]
        result["message_id"] = 46 + len(delivered)
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    monkeypatch.setattr(proactive, "_generate_proactive_reply", complete)
    monkeypatch.setattr(adapter, "request", request_adapter(request))
    raw = _group_update("刚讲到残局")
    raw["message"]["message_id"] = 30
    await bot.handle_event(Event.parse_event(raw))
    if task := pause._waiting.get(-8):
        await asyncio.wait_for(task, timeout=2)
    sent = scenario == "sent" or followup
    assert bool(prompts) is (scenario not in {"off", "inactive"})
    assert delivered == (["这盘残局可以先看劫争。"] if sent else [])
    bot_rows = (await db.scalars(select(msg).where(msg.role == "bot"))).all()
    assert [row.normalized_text for row in bot_rows] == delivered
    if followup:
        try:
            assert conversation.current_conversation(-4, -8) is not None
            second = _group_update("第一手放哪里")
            second["message"]["message_id"] = 49
            await bot.handle_event(Event.parse_event(second))
            await asyncio.wait_for(followup_sent.wait(), timeout=2)
            task = conversation._tasks.get((-4, -8))
            if task is not None:
                await asyncio.wait_for(task, timeout=2)
            assert delivered == (
                ["这盘残局可以先看劫争。", "我会先从角落试一手。"]
                if scenario == "followup"
                else ["这盘残局可以先看劫争。"]
            )
        finally:
            conversation.close_conversation(-4, -8, reason="test cleanup")
    elif scenario == "sent":
        assert cfg.proactive_count == 1
        await bot.handle_event(Event.parse_event(raw))
        if task := pause._waiting.get(-8):
            await asyncio.wait_for(task, timeout=2)
        assert len(prompts) == len(delivered) == 1
    else:
        assert not cfg.proactive_count
