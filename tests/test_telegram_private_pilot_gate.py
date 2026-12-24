"""No registered matcher, settings, or live Bot; run only synthetic authorization."""

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_ai_chat import chat
from test_telegram_private_transport import TELEGRAM_ID, _update
from test_telegram_text_pacer_integration import _bot, platform, runtime

__all__ = ["chat", "platform", "runtime"]
_STORAGE_ID = -171


@pytest.mark.asyncio
async def test_policy_is_disabled_by_default_and_limits_native_bot_and_user(
    runtime: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_gate as gate,
    )

    adapter, _ = runtime
    bot = _bot(adapter, "12")
    other_bot = _bot(adapter, "13")
    event = Event.parse_event(_update())
    group = Event.parse_event(_update(chat_type="group"))
    settings = gate.TelegramPrivatePilotSettings(
        pilot_enabled=True,
        private_agent_enabled=True,
        private_agent_auto_reply=True,
        allowed_bot_users=frozenset({("12", str(TELEGRAM_ID))}),
    )
    unused_session: Any = object()
    lookup = AsyncMock()
    guest = AsyncMock(return_value=True)
    monkeypatch.setattr(gate, "resolve_telegram_private_agent_identity", lookup)
    assert (
        await gate.authorize_telegram_private_pilot(bot, event, unused_session) is None
    )
    assert (
        await gate.authorize_telegram_private_pilot(
            bot, event, unused_session, settings=settings
        )
        is None
    )
    for name in ("pilot_enabled", "private_agent_enabled", "private_agent_auto_reply"):
        disabled = replace(settings, **{name: False})
        assert (
            await gate.authorize_telegram_private_pilot(
                bot, event, unused_session, settings=disabled, guest_allowed=guest
            )
            is None
        )
    for sender, msg, rules in (
        (other_bot, event, settings),
        (bot, group, settings),
        (bot, event, replace(settings, allowed_bot_users=frozenset({("12", "9")}))),
    ):
        assert (
            await gate.authorize_telegram_private_pilot(
                sender, msg, unused_session, settings=rules, guest_allowed=guest
            )
            is None
        )
    lookup.assert_not_awaited()
    guest.assert_not_awaited()


@pytest.mark.asyncio
async def test_guest_decision_is_required_and_not_cached(
    chat: Any, runtime: Any
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.pilot_gate import (
        TelegramPrivatePilotSettings,
        authorize_telegram_private_pilot,
    )

    adapter, _ = runtime
    bot = _bot(adapter, "12")
    event = Event.parse_event(_update())
    settings = TelegramPrivatePilotSettings(
        pilot_enabled=True,
        private_agent_enabled=True,
        private_agent_auto_reply=True,
        allowed_bot_users=frozenset({("12", str(TELEGRAM_ID))}),
    )
    guest = AsyncMock(side_effect=[True, False])
    async with chat.factory() as db:
        # The fixture's equal-number QQ account is not an enrolled Telegram user.
        assert (
            await authorize_telegram_private_pilot(
                bot, event, db, settings=settings, guest_allowed=guest
            )
            is None
        )
        guest.assert_not_awaited()
        db.add(
            chat.user(
                user_id=_STORAGE_ID, platform="telegram", platform_id=str(TELEGRAM_ID)
            )
        )
        await db.commit()
        actor = await authorize_telegram_private_pilot(
            bot, event, db, settings=settings, guest_allowed=guest
        )
        assert actor is not None and actor.storage_user_id == _STORAGE_ID
        assert (
            await authorize_telegram_private_pilot(
                bot, event, db, settings=settings, guest_allowed=guest
            )
            is None
        )
    assert [args.args for args in guest.await_args_list] == [(actor,), (actor,)]


@pytest.mark.asyncio
async def test_unavailable_gate_does_not_intercept_the_legacy_chat(
    chat: Any, runtime: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_gate as gate,
    )

    adapter, _ = runtime
    bot = _bot(adapter, "12")
    status = await chat.ask("/对话")
    assert "已进入" in status[0]
    event = Event.parse_event(_update("仍然走显式对话"))
    settings = gate.TelegramPrivatePilotSettings(
        pilot_enabled=True,
        private_agent_enabled=True,
        private_agent_auto_reply=True,
        allowed_bot_users=frozenset({("12", str(TELEGRAM_ID))}),
    )
    monkeypatch.setattr(gate, "_GUEST_POLICY_TIMEOUT_SECONDS", 0.01)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def stalled_policy(_actor: Any) -> bool:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    async with chat.factory() as db:
        assert (
            await gate.authorize_telegram_private_pilot(
                bot, event, db, settings=settings, guest_allowed=stalled_policy
            )
            is None
        )
    assert started.is_set() and cancelled.is_set()
    monkeypatch.setattr(chat.core, "_client", None)
    monkeypatch.setattr(chat.core, "_get_client", lambda *_args: None)
    assert "AI 服务尚未配置" in (await chat.ask("仍然走显式对话"))[0]
    assert "已退出" in (await chat.ask("/退出"))[0]


@pytest.mark.asyncio
async def test_explicit_enrollment_rejects_changed_database_identity(
    chat: Any, runtime: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_gate as gate,
    )

    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    adapter, _ = runtime
    bot = _bot(adapter, "12")
    event = Event.parse_event(_update())
    guest = AsyncMock(return_value=True)
    user_id = str(TELEGRAM_ID)
    old = gate.TelegramPrivatePilotEnrollment("12", user_id, _STORAGE_ID - 1)
    current = gate.TelegramPrivatePilotEnrollment("12", user_id, _STORAGE_ID)
    settings = gate.TelegramPrivatePilotSettings.from_enrollment
    assert not settings(frozenset({current})).active
    assert not settings(frozenset({old, current}), pilot_enabled=True).active
    with pytest.raises(ValueError, match="Invalid Telegram"):
        gate.TelegramPrivatePilotEnrollment("12", "0009", _STORAGE_ID)

    async with chat.factory() as db:
        db.add(chat.user(user_id=_STORAGE_ID, platform="telegram", platform_id=user_id))
        await db.commit()
        assert (
            await gate.authorize_telegram_private_pilot(
                bot,
                event,
                db,
                settings=settings(frozenset({old}), pilot_enabled=True),
                guest_allowed=guest,
            )
            is None
        )
        guest.assert_not_awaited()
        actor = await gate.authorize_telegram_private_pilot(
            bot,
            event,
            db,
            settings=settings(frozenset({current}), pilot_enabled=True),
            guest_allowed=guest,
        )
        assert actor is not None and actor.storage_user_id == _STORAGE_ID
        guest.assert_awaited_once_with(actor)
