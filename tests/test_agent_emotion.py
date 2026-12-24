from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import nonebot
import pytest

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if nonebot.get_plugin("yawn_core") is None:
    nonebot.load_from_toml("pyproject.toml")

from src.plugins.yawn_core.yawn_agent.speech.emotion import (
    EMOTION_HALF_LIFE_MINUTES,
    emotion_context_state,
    emotion_public_state,
    resolve_emotion_state,
    update_emotion_state,
)


def _now() -> datetime:
    return datetime(2026, 8, 31, 3, 30, tzinfo=timezone.utc)


def test_dynamic_emotion_starts_neutral_and_keeps_prompt_sparse() -> None:
    public = emotion_public_state({}, now=_now(), expressiveness=4)
    assert public["label"] == "neutral"
    assert public["intensity"] == 0.0
    assert public["updatedAt"] is None
    assert emotion_context_state({}, now=_now(), expressiveness=4) == {}


def test_only_declared_reply_stance_changes_emotion() -> None:
    from src.plugins.yawn_core.yawn_agent.speech.plan import speech_plan_from_text
    from src.plugins.yawn_core.yawn_agent.speech.rhythm import declared_emotion

    for body in (
        "垃圾回收为什么慢",
        "他说你是废物，闭嘴",
        "谢谢你真棒",
        "哈哈哈哈",
        "引用【节奏:整段|不耐】",
    ):
        assert declared_emotion(body) is None
    assert declared_emotion("【节奏:整段】普通聊天") is None
    assert declared_emotion("【节奏:整段|发火】普通聊天") is None
    reply = "【节奏:分条|关切】明白了|||先歇会儿"
    plan = speech_plan_from_text(reply)
    assert plan.emotion == "concerned"
    assert plan.parts == ("明白了", "先歇会儿")
    assert "关切" not in plan.visible_text
    assert declared_emotion("【节奏:整段|平静】嗯") == "neutral"


def test_decays_without_reinforcement_and_never_crosses_speakers() -> None:
    state = update_emotion_state({}, "amused", now=_now(), actor=34)
    assert state["source"] == "dialogue" and state["label"] == "amused"
    first = resolve_emotion_state(state, now=_now())
    half = resolve_emotion_state(
        state, now=_now() + timedelta(minutes=EMOTION_HALF_LIFE_MINUTES)
    )
    assert half.intensity == pytest.approx(first.intensity / 2, rel=0.02)
    assert abs(half.valence) < abs(first.valence)
    assert emotion_context_state(state, actor=34, now=_now())["label"] == "amused"
    assert not emotion_context_state(state, actor=35, now=_now())
    assert not emotion_context_state(state, actor=34, now=_now() + timedelta(hours=4))
    assert (
        update_emotion_state(state, "amused", actor=34, now=_now())["intensity"]
        > state["intensity"]
    )
    assert (
        update_emotion_state(state, "amused", actor=35, now=_now())["intensity"]
        == state["intensity"]
    )
    assert update_emotion_state(state, "neutral", actor=34, now=_now()) == {}
    assert update_emotion_state(state, None, actor=34, now=_now()) == state
    assert "actor" not in repr(emotion_public_state(state, now=_now()))


def test_persona_expressiveness_controls_visibility_not_the_underlying_state() -> None:
    state = update_emotion_state({}, "amused", now=_now())
    quiet = emotion_public_state(state, now=_now(), expressiveness=0)
    expressive = emotion_public_state(state, now=_now(), expressiveness=4)
    assert quiet["label"] == expressive["label"] == "amused"
    assert quiet["intensity"] == expressive["intensity"]
    assert quiet["expressionIntensity"] < expressive["expressionIntensity"]


def test_irritated_expression_hint_never_authorizes_retaliation() -> None:
    state = update_emotion_state({}, "irritated", now=_now())
    context = emotion_context_state(state, now=_now(), expressiveness=4)
    assert context["label"] == "irritated"
    assert "不得攻击" in context["expression_hint"]
    assert "报复" in context["expression_hint"]


@pytest.mark.asyncio
async def test_group_listener_never_interprets_member_words_as_emotion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from src.plugins.yawn_core.yawn_agent.adapters.qq import agent
    from src.plugins.yawn_core.yawn_agent.group.messages import (
        NormalizedMessage,
        SegmentNode,
    )

    config = SimpleNamespace(
        enabled=True,
        reply_trigger_enabled=True,
        explicit_wakeup_enabled=True,
        short_conversation_enabled=False,
        emotion_state={},
    )
    persisted_states: list[dict[str, object]] = []

    class Session:
        async def get(self, *_args: object, **_kwargs: object) -> None:
            return None

    async def get_config(*_args: object, **_kwargs: object) -> object:
        return config

    async def runtime_enabled(*_args: object, **_kwargs: object) -> bool:
        return True

    async def allowed(*_args: object, **_kwargs: object) -> bool:
        return True

    async def parse(*_args: object, **_kwargs: object) -> NormalizedMessage:
        return NormalizedMessage(
            plain_text="谢谢你，刚才解释得真棒",
            segments=[
                SegmentNode(
                    type="text",
                    data={"text": "谢谢你，刚才解释得真棒"},
                    text="谢谢你，刚才解释得真棒",
                )
            ],
        )

    async def persist(*_args: object, **_kwargs: object) -> None:
        persisted_states.append(dict(config.emotion_state))

    monkeypatch.setattr(agent, "GroupMessageEvent", SimpleNamespace)
    monkeypatch.setattr(agent, "get_or_create_config", get_config)
    monkeypatch.setattr(agent, "agent_runtime_enabled", runtime_enabled)
    monkeypatch.setattr(agent, "check_feature_permission", allowed)
    monkeypatch.setattr(agent, "parse_message", parse)
    monkeypatch.setattr(agent, "_persist_message", persist)
    monkeypatch.setattr(
        agent,
        "resolve_trigger",
        lambda *_args, **_kwargs: agent.TriggerDecision(
            respond=True, source="mention", mentioned=True
        ),
    )
    monkeypatch.setattr(agent, "enqueue", lambda *_args, **_kwargs: False)

    event = SimpleNamespace(
        group_id=123,
        message_id=456,
        message=(),
        reply=None,
        to_me=True,
        get_user_id=lambda: "789",
    )
    bot = SimpleNamespace(self_id="100")
    await agent.handle_group_agent_message(bot, event, Session())

    assert persisted_states == [{}]


@pytest.mark.asyncio
async def test_privacy_opt_out_stops_emotion_update_before_message_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from src.plugins.yawn_core.yawn_agent.adapters.qq import agent

    config = SimpleNamespace(enabled=True, emotion_state={})
    parsed = False

    class Session:
        async def get(self, *_args: object, **_kwargs: object) -> object:
            return SimpleNamespace(opted_out=True)

    async def get_config(*_args: object, **_kwargs: object) -> object:
        return config

    async def runtime_enabled(*_args: object, **_kwargs: object) -> bool:
        return True

    async def allowed(*_args: object, **_kwargs: object) -> bool:
        return True

    async def parse(*_args: object, **_kwargs: object) -> None:
        nonlocal parsed
        parsed = True

    monkeypatch.setattr(agent, "GroupMessageEvent", SimpleNamespace)
    monkeypatch.setattr(agent, "get_or_create_config", get_config)
    monkeypatch.setattr(agent, "agent_runtime_enabled", runtime_enabled)
    monkeypatch.setattr(agent, "check_feature_permission", allowed)
    monkeypatch.setattr(agent, "parse_message", parse)

    event = SimpleNamespace(
        group_id=123,
        message_id=456,
        message=(),
        reply=None,
        to_me=True,
        get_user_id=lambda: "789",
    )
    bot = SimpleNamespace(self_id="100")
    await agent.handle_group_agent_message(bot, event, Session())

    assert parsed is False
    assert config.emotion_state == {}
