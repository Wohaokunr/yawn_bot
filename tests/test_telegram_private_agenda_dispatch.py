"""The opt-in agenda route is local, private, and does not invoke a model."""

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_private_text_pilot import (
    _NOW,
    _STORAGE_ID,
    chat,
    pilot,
    platform,
    runtime,
)
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_agenda_route_returns_same_identity_only_and_rechecks_guest(
    pilot: Any, tmp_path: "Path", monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent import telegram_private_text_pilot as module
    from src.plugins.yawn_core.yawn_agent.telegram_private_agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_agent_identity import (
        TelegramPrivateAgentIdentity,
    )
    from src.plugins.yawn_core.yawn_agent.telegram_private_history import (
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    build, enable, sent, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    await enable()
    root = tmp_path.resolve()
    access = True
    complete = AsyncMock(side_effect=AssertionError("agenda is a local command"))

    async def guest(_actor: Any) -> bool:
        return access

    def put(bot_id: str, mapping: int, title: str) -> None:
        scope = TelegramTextHistoryKey(
            int(bot_id),
            TelegramPrivateAgentIdentity(
                ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(TELEGRAM_ID)),
                mapping,
            ),
        )
        assert provision_telegram_private_agenda(
            root,
            scope,
            (
                TelegramAgendaItem(1, "task", title, None, done=False),
                TelegramAgendaItem(2, "task", "完成的任务", None, done=True),
            ),
        )

    put(bot.self_id, _STORAGE_ID, "我的 <b>原样任务</b>")
    put(bot.self_id, _STORAGE_ID - 1, "另一个身份绑定")
    put("99", _STORAGE_ID, "另一个 Bot")
    (root / f"{_STORAGE_ID}.json").write_text("QQ 私密日程", encoding="utf-8")

    async def dispatch(chat_type: str = "private") -> None:
        await bot.handle_event(
            Event.parse_event(_update("/我的日程", chat_type=chat_type))
        )

    await dispatch()
    assert not sent
    matcher = register_private_text_pilot(
        build(complete, agenda_root=root, guest_allowed=guest), clock=lambda: _NOW
    )
    try:
        await dispatch("supergroup")
        assert not sent
        await dispatch()
        assert len(sent) == 1
        assert "我的 <b>原样任务</b>" in sent[0]["text"]
        assert all(
            word not in sent[0]["text"] for word in ("完成的任务", "另一个", "QQ")
        )
        assert "parse_mode" not in sent[0]
        original = module.format_telegram_private_agenda

        def revoke(*args: Any) -> str:
            nonlocal access
            output = original(*args)
            access = False
            return output

        monkeypatch.setattr(module, "format_telegram_private_agenda", revoke)
        await dispatch()
        await dispatch()
        assert len(sent) == 1
        complete.assert_not_awaited()
    finally:
        matcher.destroy()
