"""Exercise canonical Telegram identity changes with synthetic SQLite records."""

from datetime import datetime, timezone
from typing import Any

import pytest
from nonebot.adapters.telegram.event import Event
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import select
from test_telegram_private_text_pilot import chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime"]

_NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
_ALTERNATE_STORAGE = -199
_ALTERNATE_NATIVE = "9919919"


@pytest.mark.asyncio
async def test_pilot_does_not_reuse_history_after_mapping_changes_and_returns(
    pilot: Any, chat: Any
) -> None:
    build, enable, _, bot = pilot
    await enable()
    seen = []

    async def complete(messages: Any, _tools: Any, *, tool_choice: str) -> Any:
        assert tool_choice == "auto"
        seen.append([entry for entry in messages if entry["role"] != "system"])
        return ChatCompletionMessage(role="assistant", content="收到。")

    runner = build(complete)
    assert await runner.handle(
        bot, Event.parse_event(_update("旧映射的内容")), now=_NOW
    ) == ("1",)

    async with chat.factory.begin() as db:
        prior = await db.scalar(
            select(chat.user).where(
                chat.user.platform == "telegram",
                chat.user.platform_id == str(TELEGRAM_ID),
            )
        )
        prior_id = prior.user_id
        prior.platform_id = _ALTERNATE_NATIVE
        await db.flush()
        db.add(
            chat.user(
                user_id=_ALTERNATE_STORAGE,
                platform="telegram",
                platform_id=str(TELEGRAM_ID),
            )
        )

    assert await runner.handle(
        bot, Event.parse_event(_update("新映射的内容")), now=_NOW
    ) == ("2",)

    async with chat.factory.begin() as db:
        replacement = await db.get(chat.user, _ALTERNATE_STORAGE)
        replacement.platform_id = "9919920"
        await db.flush()
        prior = await db.get(chat.user, prior_id)
        prior.platform_id = str(TELEGRAM_ID)

    assert await runner.handle(
        bot, Event.parse_event(_update("映射恢复后的内容")), now=_NOW
    ) == ("3",)
    assert seen == [
        [{"role": "user", "content": "旧映射的内容"}],
        [{"role": "user", "content": "新映射的内容"}],
        [{"role": "user", "content": "映射恢复后的内容"}],
    ]
