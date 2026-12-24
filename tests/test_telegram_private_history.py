"""Only delivered pairs from the same Telegram identity reach multi-turn context."""

from datetime import datetime, timezone
from typing import Any

import pytest
from openai.types.chat import ChatCompletionMessage
from test_platform_identity import platform

__all__ = ["platform"]
_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
_TTL = 300.0
_MAX_CHARS = 8_000


@pytest.fixture
def setup(platform: Any) -> Any:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramPrivateTextHistory,
        TelegramTextHistoryKey,
    )

    def key(
        bot_id: int = 12,
        native_id: str = "23",
        storage_id: int = -1,
        name: str = "telegram",
    ) -> TelegramTextHistoryKey:
        actor = agent_identity.TelegramPrivateAgentIdentity(
            platform.ChatIdentity(
                platform.Platform(name), platform.IdentityKind.USER, native_id
            ),
            storage_id,
        )
        return TelegramTextHistoryKey(bot_id, actor)

    clock = [0.0]
    return TelegramPrivateTextHistory(clock=lambda: clock[0]), key, clock


@pytest.mark.asyncio
async def test_second_turn_sees_only_confirmed_history_for_exact_scope(
    setup: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.text_turn import (
        run_telegram_private_text_with_history,
    )

    history, key, _ = setup
    own = key()
    assert history.record_delivered(own, "我叫小猫", "记住了")
    assert history.record_delivered(key(bot_id=99), "另一个 Bot", "不应出现")
    assert history.record_delivered(key(native_id="24"), "不同私聊", "不应出现")
    assert history.record_delivered(key(storage_id=-4), "旧身份映射", "不应出现")
    with pytest.raises(ValueError):
        key(name="qq")

    async def complete(messages: Any, tools: Any, *, tool_choice: str) -> Any:
        assert not tools and tool_choice == "none"
        assert [entry for entry in messages if entry["role"] != "system"] == [
            {"role": "user", "content": "我叫小猫"},
            {"role": "assistant", "content": "记住了"},
            {"role": "user", "content": "我叫什么？"},
        ]
        return ChatCompletionMessage(role="assistant", content="小猫。")

    answer = await run_telegram_private_text_with_history(
        own,
        history,
        "我叫什么？",
        (),
        now=_NOW,
        complete=complete,
    )
    assert answer.text == "小猫。"
    assert len(history.prior(own)) == 1  # Generating isn't delivery.
    history.clear(own)
    assert not history.prior(own)
    assert history.prior(key(bot_id=99))


def test_turn_budget_and_retention_are_bounded(setup: Any) -> None:
    history, key, clock = setup
    own = key()
    for i in range(6):
        assert history.record_delivered(own, str(i), "答")
    assert [p.user for p in history.prior(own)] == ["2", "3", "4", "5"]
    assert not history.record_delivered(own, "长" * _MAX_CHARS, "答")
    assert history.record_delivered(own, "x" * (_MAX_CHARS - 1), "答")
    assert len(history.prior(own)) == 1
    clock[0] = _TTL - 1
    assert history.prior(own)
    clock[0] = _TTL
    assert not history.prior(own)


def test_global_bound_evicts_oldest_without_mixing_private_chats(setup: Any) -> None:
    history, key, _ = setup
    for i in range(1, 66):
        assert history.record_delivered(
            key(native_id=str(i), storage_id=-i), str(i), "答"
        )
    assert not history.prior(key(native_id="1", storage_id=-1))
    assert [p.user for p in history.prior(key(native_id="65", storage_id=-65))] == [
        "65"
    ]


def test_clear_scope_drops_old_mappings_but_preserves_other_scopes(setup: Any) -> None:
    history, key, _ = setup
    current = key()
    outdated = key(storage_id=-5)
    other_bot, other_user = key(bot_id=99), key(native_id="24")
    for entry in (current, outdated, other_bot, other_user):
        assert history.record_delivered(entry, "问题", "回答")

    history.clear_scope(current.bot_id, current.actor.user)

    assert not history.prior(current) and not history.prior(outdated)
    assert history.prior(other_bot) and history.prior(other_user)


def test_retaining_new_mapping_leaves_current_and_other_scopes(setup: Any) -> None:
    history, key, _ = setup
    current, replaced = key(), key(storage_id=-8)
    other_bot = key(bot_id=99, storage_id=-8)
    other_user = key(native_id="24", storage_id=-8)
    for entry in (current, replaced, other_bot, other_user):
        assert history.record_delivered(entry, "问题", "回答")

    history.retain_authorized_mapping(current)

    assert not history.prior(replaced)
    assert history.prior(current) and history.prior(other_bot)
    assert history.prior(other_user)
