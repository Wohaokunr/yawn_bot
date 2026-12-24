"""Test canonical private Telegram identity and permission in a synthetic SQLite."""

from typing import Any

import pytest
from nonebot.adapters.telegram.event import Event
from sqlalchemy import select
from test_telegram_ai_chat import chat
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat"]

_TG_STORAGE = 501


@pytest.mark.asyncio
async def test_same_numeric_qq_identity_never_authorizes_or_receives_telegram_turn(
    chat: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )

    event = Event.parse_event(_update("/对话 hello"))
    async with chat.factory() as db:
        # The existing fixture has a same-number QQ row, but no Telegram row.
        assert (
            await agent_identity.resolve_telegram_private_agent_identity(event, db)
            is None
        )
        assert [
            (row.platform, row.user_id)
            for row in (await db.scalars(select(chat.user))).all()
        ] == [("qq", TELEGRAM_ID)]
        db.add(
            chat.user(
                user_id=_TG_STORAGE, platform_id=str(TELEGRAM_ID), platform="telegram"
            )
        )
        db.add(chat.feature(user_id=TELEGRAM_ID, feature="ai_chat", enabled=False))
        await db.commit()
        target = await agent_identity.resolve_telegram_private_agent_identity(event, db)
        assert target is not None and target.storage_user_id == _TG_STORAGE
        assert target.user.platform.value == "telegram"
        assert target.user.platform_id == str(TELEGRAM_ID)

        flag = chat.feature(user_id=_TG_STORAGE, feature="ai_chat", enabled=False)
        db.add(flag)
        await db.commit()
        assert (
            await agent_identity.resolve_telegram_private_agent_identity(event, db)
            is None
        )
        flag.enabled = True
        await db.commit()
        assert (
            await agent_identity.resolve_telegram_private_agent_identity(event, db)
            == target
        )


@pytest.mark.asyncio
async def test_group_bot_and_media_are_not_private_agent_text(chat: Any) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )

    group = _update("text", chat_type="group")
    bot = _update("text")
    bot["message"]["from"]["is_bot"] = True
    for update in (group, bot, _update(text=None)):
        event = Event.parse_event(update)
        # Even an unusable DB object is safe: invalid scope never queries it.
        assert (
            await agent_identity.resolve_telegram_private_agent_identity(
                event, object()
            )
            is None
        )
    assert not chat.sent
