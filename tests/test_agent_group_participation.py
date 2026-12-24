"""群聊参与回放。使用本地 SQLite 和真实策略，模型、时钟、网络均由测试控制。"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_agent_bot_bond import _session_factory
from test_agent_idle_warmup import (
    BOT,
    DAY,
    GROUP,
    AgentAudit,
    GroupAgentConfig,
    GroupAgentMessage,
    _config,
    _message,
    _seed,
    _Sim,
    outbound,
    policy,
    proactive,
)

from src.plugins.yawn_core.data_models.agent_memory import AgentPrivacy
from src.plugins.yawn_core.data_models.checkin_user import CheckinUser
from src.plugins.yawn_core.yawn_agent.adapters.qq import agent
from src.plugins.yawn_core.yawn_agent.context import loader as context_loader
from src.plugins.yawn_core.yawn_agent.group import (
    conversation,
)
from src.plugins.yawn_core.yawn_agent.group import (
    message_store as group_message_store,
)
from src.plugins.yawn_core.yawn_agent.group.messages import (
    NormalizedMessage,
    SegmentNode,
)
from src.plugins.yawn_core.yawn_agent.group.participation import pause
from src.plugins.yawn_core.yawn_agent.group.participation.timing import (
    Pace,
    measure_pace,
    mood_weight,
)
from src.plugins.yawn_core.yawn_agent.group.participation.turn import Candidate
from src.plugins.yawn_core.yawn_agent.group.participation.window import recent_window
from src.plugins.yawn_core.yawn_agent.prompts import group as prompt
from src.plugins.yawn_core.yawn_agent.prompts.persona import PersonaCard
from src.plugins.yawn_core.yawn_agent.speech.emotion import update_emotion_state

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

NOW = DAY.replace(hour=10)
BOTS = [SimpleNamespace(self_id=str(BOT))]
SPEAK = '{"action":"speak","text":"【节奏:整段|好奇】这盘是不是还有个双劫？"}'


def _pace(*events: tuple[int, int]) -> Pace:
    return measure_pace(
        [
            (NOW - timedelta(seconds=ago), user, "bot" if user == BOT else "member")
            for ago, user in events
        ]
    )


def test_turns_ignore_fragments_old_threads_and_own_message_bubbles() -> None:
    solo = _pace((0, 7), (3, 7), (5, 7), (480, 9))
    assert solo.turns == solo.people == 1 and not solo.weight
    assert solo.continuing
    assert solo.summary()["median_gap_s"] is None
    dyad = _pace((0, 7), (4, 8), (7, 7), (12, 8))
    open_chat = _pace((0, 7), (4, 8), (7, 9), (12, 8))
    slow = _pace((0, 7), (65, 8), (140, 9))
    split = _pace((0, 7), (5, 7), (9, 8), (13, 9), (26, BOT), (29, BOT))
    assert dyad.weight < open_chat.weight
    assert dyad.pause < split.pause < slow.pause
    assert split.bot_turns == 1 and split.turns == len({7, 8, 9})
    assert split.weight < open_chat.weight


def test_mood_only_modulates_current_speaker_and_decays_under_persona_cap() -> None:
    state = update_emotion_state({}, "irritated", now=NOW, actor=7)
    config = _config(emotion_state=state)
    assert (
        mood_weight(config, NOW, 7)
        < mood_weight(config, NOW + timedelta(minutes=35), 7)
        < 1
    )
    assert mood_weight(config, NOW, 8) == mood_weight(config, NOW, None) == 1
    assert mood_weight(config, NOW + timedelta(hours=4), 7) == 1
    config.emotion_state = update_emotion_state({}, "amused", now=NOW, actor=7)
    assert mood_weight(config, NOW, 7) > 1
    pace = _pace((0, 7), (16, 8), (29, 9))
    snapshot = policy.ActivitySnapshot(last_member_message_at=NOW, last_message_at=NOW)
    config.persona_enabled = True
    odds = []
    for level in range(5):
        config.persona_profile = PersonaCard(sociability=level).storage_dict()
        decision = policy.evaluate_opportunity(
            config, snapshot, NOW + timedelta(seconds=40), pace=pace, actor=7
        )
        odds.append(decision.probability)
    assert (
        odds == sorted(odds)
        and odds[0] < odds[-1] <= config.proactive_active_probability
    )


@pytest.mark.parametrize(
    "raw",
    [
        "wait",
        "close",
        "false",
        "null",
        '{"action":"speak","text":{"action":"wait"}}',
        '{"action":"speak","message":{"segments":[{"type":"text","text":false}]}}',
        '{"speak":"false","text":"不能发"}',
        '{"action":"speak","speak":false,"text":"不能发"}',
        '{"action":"wait","speak":true,"text":"不能发"}',
    ],
)
def test_silence_has_no_sendable_body(raw: str) -> None:
    decision = policy.decide_proactive_reply(raw)
    assert not decision.should_speak
    assert not decision.text and not decision.segments


@pytest_asyncio.fixture
async def room(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Sim]:
    engine, _ = await _session_factory()
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: CheckinUser.__table__.create(sync, checkfirst=True)
        )
    factory = async_sessionmaker(engine, expire_on_commit=True)
    await _seed(
        factory,
        proactive_active_probability=1.0,
        proactive_probability=0.0,
        explicit_wakeup_enabled=False,
    )
    sim = _Sim(monkeypatch, factory, lambda _: SPEAK)
    sim.now = NOW
    monkeypatch.setattr(proactive, "get_bots", lambda: {str(BOT): BOTS[0]})
    monkeypatch.setattr(proactive, "_load_context", context_loader.load_context)
    monkeypatch.setattr(proactive, "build_messages", prompt.build_messages)
    monkeypatch.setattr(context_loader, "now_beijing", lambda: sim.now)
    monkeypatch.setattr(group_message_store, "now_beijing", lambda: sim.now)
    monkeypatch.setattr(pause, "_probes", OrderedDict())
    try:
        yield sim
    finally:
        pause.interrupt(GROUP)
        agent.drop_bare_call((BOT, GROUP, 7))
        conversation.close_conversation(BOT, GROUP, reason="测试结束")
        await engine.dispose()


async def _candidate(room: _Sim) -> Candidate:
    async with room.factory() as db:
        db.add(AgentPrivacy(group_id=GROUP, user_id=11, opted_out=True))
        for seconds, user, body in (
            (1200, 7, "旧话题的双劫"),
            (110, 11, "不允许进入群记忆"),
            (90, 9, "这盘围棋还没下完"),
            (60, 8, "棋盘上还有两个角"),
            (40, 7, "这里能不能再打一次劫"),
        ):
            row = _message(room.now - timedelta(seconds=seconds), user_id=user)
            row.normalized_text = body
            db.add(row)
        other = _message(room.now - timedelta(seconds=20))
        other.bot_id = BOT + 1
        other.normalized_text = "另一个机器人的消息"
        db.add(other)
        await db.commit()
        cfg = await db.get(GroupAgentConfig, GROUP)
        window = await recent_window(db, cfg, BOT, room.now)
        assert window and window.pace.people == len({7, 8, 9})
        return Candidate(GROUP, BOT, window=window)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    ["new_message", "unrecorded", "disabled", "limit", "persona", "during_prepare"],
)
async def test_changed_room_withdraws_draft_without_charge(
    room: _Sim,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    candidate = await _candidate(room)

    async def modify() -> None:
        async with room.factory() as db:
            cfg = await db.get(GroupAgentConfig, GROUP)
            if change == "new_message":
                db.add(_message(room.now, user_id=10))
            elif change == "unrecorded":
                pause.interrupt(GROUP)
            elif change == "limit":
                cfg.daily_limit = 0
            elif change == "persona":
                cfg.persona_version += 1
            else:
                cfg.proactive_active_enabled = False
            await db.commit()

    async def generate(messages: list[Any], **_kwargs: Any) -> str:
        assert not proactive.group_lock(GROUP, BOT).locked()
        room.llm_calls += 1
        combined = json.dumps(messages, ensure_ascii=False)
        assert "这里能不能再打一次劫" in combined and "active_interject" in combined
        assert "旧话题的双劫" not in combined and "另一个机器人的消息" not in combined
        assert "不允许进入群记忆" not in combined
        assert "3 位群友说了 3 轮" in combined
        if change != "during_prepare":
            await modify()
        return SPEAK

    async def prepare(plan: Any, **_kwargs: Any) -> Any:
        assert not proactive.group_lock(GROUP, BOT).locked()
        await modify()
        return plan

    monkeypatch.setattr(proactive, "_generate_proactive_reply", generate)
    monkeypatch.setattr(proactive, "_prepare_proactive_message", prepare)
    outcome = await proactive._process_candidate_impl(candidate, BOTS)
    assert outcome == "interrupted"
    assert room.llm_calls == 1 and not room.sent
    async with room.factory() as db:
        cfg = await db.get(GroupAgentConfig, GROUP)
        assert not cfg.proactive_count and not cfg.last_proactive_at
        assert await db.scalar(select(AgentAudit.id)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["sent", "unknown", "failed"])
async def test_delivery_tracks_only_what_reached_the_room(
    room: _Sim,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    candidate = await _candidate(room)
    if status != "sent":
        monkeypatch.setattr(
            proactive,
            "send_prepared_outbound",
            AsyncMock(
                return_value=outbound.SendResult(
                    sent=False,
                    message_id=None,
                    normalized_text="双劫",
                    segment_types=("text",),
                    delivery_state=(
                        outbound.DELIVERY_UNKNOWN
                        if status == "unknown"
                        else outbound.DELIVERY_CONFIRMED_FAILURE
                    ),
                )
            ),
        )
    outcome = await proactive._process_candidate_impl(candidate, BOTS)
    assert (
        outcome
        == {"sent": "speak", "unknown": "delivery_unknown", "failed": "send_failed"}[
            status
        ]
    )
    async with room.factory() as db:
        cfg = await db.get(GroupAgentConfig, GROUP)
        assert cfg.proactive_count == int(status != "failed")
        assert bool(cfg.last_proactive_at) is (status != "failed")
        assert bool(cfg.emotion_state) is (status == "sent")
        if status == "sent":
            assert cfg.emotion_state["actor"] == candidate.actor
            assert "节奏" not in room.sent[0][1]
            assert cfg.active_topic and "节奏" not in cfg.active_topic
        saved = await db.scalar(
            select(GroupAgentMessage.id).where(GroupAgentMessage.role == "bot")
        )
        assert bool(saved) is (status == "sent")
        audit = (await db.execute(select(AgentAudit))).scalar_one()
        assert audit.arguments["scene"] == "active"
        assert audit.arguments["turns"] == len({7, 8, 9})


async def _incoming(
    room: _Sim, monkeypatch: pytest.MonkeyPatch, message_id: int, *, kind: str = "open"
) -> None:
    text = "小助手" if kind == "disabled_wake" else "看这盘棋的右上角"
    normal = NormalizedMessage(
        plain_text=text,
        segments=[SegmentNode(type="text", data={"text": text}, text=text)],
        mentions=[8] if kind == "peer" else [],
        reply_chain=[{"user_id": 8, "message_id": 3}] if kind == "reply" else [],
    )
    event = SimpleNamespace(
        group_id=GROUP,
        message_id=message_id,
        message=(),
        reply=None,
        to_me=kind == "explicit",
        get_user_id=lambda: "7",
        get_plaintext=lambda: text,
        sender=SimpleNamespace(card="小七", nickname="七", role="member", title=None),
    )
    monkeypatch.setattr(agent, "GroupMessageEvent", SimpleNamespace)
    monkeypatch.setattr(agent, "agent_runtime_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(agent, "check_feature_permission", AsyncMock(return_value=True))
    monkeypatch.setattr(agent, "parse_message", AsyncMock(return_value=normal))
    async with room.factory() as db:
        await agent.handle_group_agent_message(BOTS[0], event, db)


@pytest.mark.asyncio
async def test_newest_pause_is_judged_once_and_never_resampled_by_minute_tick(
    room: _Sim,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一个真人锚点。人为让抽样必过，模型选 wait 后 12 分钟内不再打扰。"""
    room.replies = lambda _: '{"action":"wait","reason":"先听听"}'
    await room.human_says(NOW - timedelta(seconds=100))
    room.now = NOW - timedelta(seconds=60)
    await _incoming(room, monkeypatch, -701)
    previous = pause._waiting[GROUP]
    room.now = NOW
    monkeypatch.setattr(pause, "MIN_PAUSE", 0)
    monkeypatch.setattr(Pace, "pause", property(lambda _self: 0.0))
    await _incoming(room, monkeypatch, -702)
    await asyncio.wait_for(pause._waiting[GROUP], timeout=2)
    assert previous.cancelled() and GROUP not in pause._waiting
    assert room.llm_calls == 1
    async with room.factory() as db:
        cfg = await db.get(GroupAgentConfig, GROUP)
        assert cfg.last_agent_at is None and cfg.last_proactive_at is None
        assert not cfg.proactive_count
        assert await proactive.active_backoff(db, cfg, room.now + timedelta(minutes=3))
        assert not await proactive.active_backoff(
            db, cfg, room.now + timedelta(minutes=4)
        )
    await _incoming(room, monkeypatch, -702)
    assert GROUP not in pause._waiting
    await room.run_until(NOW + timedelta(minutes=12))
    assert room.llm_calls == 1 and not room.sent


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["peer", "reply", "disabled_wake", "explicit"])
async def test_directed_messages_cancel_pending_interjection(
    room: _Sim,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    await _incoming(room, monkeypatch, -703)
    assert GROUP in pause._waiting
    queued = []
    monkeypatch.setattr(agent, "_dispatch_turn", queued.append)
    await _incoming(room, monkeypatch, -704, kind=kind)
    assert GROUP not in pause._waiting
    assert bool(queued) is (kind == "explicit")
    assert not room.llm_calls


@pytest.mark.asyncio
async def test_back_to_back_bubbles_do_not_open_model_turn(
    room: _Sim,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await room.human_says(NOW - timedelta(seconds=4))
    await room.human_says(NOW - timedelta(seconds=2))
    monkeypatch.setattr(pause, "MIN_PAUSE", 0)
    monkeypatch.setattr(Pace, "pause", property(lambda _self: 0.0))
    await _incoming(room, monkeypatch, -712)
    await asyncio.wait_for(pause._waiting[GROUP], timeout=2)
    assert not room.llm_calls and not room.sent


@pytest.mark.asyncio
async def test_new_batch_is_not_closed_by_an_older_draft(
    room: _Sim,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with room.factory() as db:
        cfg = await db.get(GroupAgentConfig, GROUP)
        cfg.short_conversation_enabled = True
        await db.commit()
    session = conversation.mark_bot_reply(BOT, GROUP, topic="围棋", source="dialogue")
    monkeypatch.setattr(conversation, "_ensure_batch_task", lambda _key: None)
    assert conversation.observe_member_message(
        BOT,
        GROUP,
        user_id=7,
        message_id=98,
        explicit_trigger=False,
        observed_at=NOW,
    )
    batch = conversation._snapshot_batch((BOT, GROUP), session)
    assert batch and conversation.conversation_is_current(batch)
    await _incoming(room, monkeypatch, -714)
    assert not conversation.conversation_is_current(batch)
    conversation.finish_followup_evaluation(batch, "close")
    assert conversation.current_conversation(BOT, GROUP) is session
    assert session.batch_message_ids == [-714] and GROUP not in pause._waiting


@pytest.mark.asyncio
async def test_close_invalidates_batch_without_cancelling_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()
    finish = asyncio.Event()
    monkeypatch.setattr(conversation, "CONVERSATION_DIRECT_QUIET_SECONDS", 0.0)

    async def deliver(batch: conversation.ConversationBatch) -> None:
        started.set()
        await finish.wait()
        assert not conversation.conversation_is_current(batch)

    conversation.mark_bot_reply(BOT, GROUP, topic="围棋", source="dialogue")
    conversation.observe_member_message(
        BOT,
        GROUP,
        user_id=7,
        message_id=521,
        explicit_trigger=False,
        followup_handler=deliver,
    )
    task = conversation._tasks[BOT, GROUP]
    await asyncio.wait_for(started.wait(), timeout=1)
    conversation.close_conversation(BOT, GROUP, reason="关闭短会话")
    finish.set()
    await asyncio.wait_for(task, timeout=1)
    assert conversation.current_conversation(BOT, GROUP) is None
