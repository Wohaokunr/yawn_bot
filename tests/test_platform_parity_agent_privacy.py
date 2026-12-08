"""Run the same group Agent privacy conversation on both registered adapters."""

from __future__ import annotations

from itertools import count
from typing import Any

import pytest
from nonebot.adapters.onebot.v11 import Adapter as OneBotAdapter
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.telegram.event import Event
from sqlalchemy import select
from test_dual_platform_smoke import QQ_GROUP_ID, _bots_with_mock_transports
from test_telegram_group_transport import GROUP_ID, _group_update, core, group_harness
from test_telegram_private_transport import QQ_BOT_ID, TELEGRAM_ID

__all__ = ["core", "group_harness"]


def _qq_event(text: str, message_id: int) -> GroupMessageEvent:
    event = OneBotAdapter.json_to_event(
        {
            "time": 1,
            "self_id": int(QQ_BOT_ID),
            "post_type": "message",
            "message_type": "group",
            "sub_type": "normal",
            "user_id": TELEGRAM_ID,  # Same external member number across both networks.
            "group_id": QQ_GROUP_ID,
            "message_id": message_id,
            "message": text,
            "raw_message": text,
            "font": 0,
            "sender": {"nickname": "QQ member", "role": "member"},
        }
    )
    assert isinstance(event, GroupMessageEvent)
    return event


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [("telegram", "qq"), ("qq", "telegram")])
async def test_group_memory_opt_out_is_scoped_to_the_confirming_platform(
    group_harness: Any, monkeypatch: pytest.MonkeyPatch, order: tuple[str, str]
) -> None:
    models, factory, *_ = group_harness
    qq, tg, qq_sends, tg_sends = _bots_with_mock_transports(monkeypatch)
    numbers = count(1)

    async def ask(platform: str, text: str) -> str:
        sent = (len(qq_sends), len(tg_sends))
        number = next(numbers)
        if platform == "qq":
            await qq.handle_event(_qq_event(text, number))
            assert (len(qq_sends), len(tg_sends)) == (sent[0] + 1, sent[1])
            reply = qq_sends[-1]
            assert reply["group_id"] == QQ_GROUP_ID
            return "".join(
                m["data"]["text"] for m in reply["message"] if m["type"] == "text"
            )
        raw = _group_update(text)
        raw["message"]["message_id"] = number
        await tg.handle_event(Event.parse_event(raw))
        assert (len(qq_sends), len(tg_sends)) == (sent[0], sent[1] + 1)
        assert tg_sends[-1]["chat_id"] == str(GROUP_ID)
        return tg_sends[-1]["text"]

    for platform in order:
        assert "参与中" in await ask(platform, "/Agent隐私 查看")

    user, membership, memory = (
        models[n] for n in ("BotUser", "UserGroup", "AgentMemory")
    )
    async with factory() as db:
        rows = (
            await db.execute(
                select(user.platform, membership.group_id, user.user_id)
                .join(membership, user.user_id == membership.user_id)
                .where(user.platform_id == str(TELEGRAM_ID))
            )
        ).all()
        assert {r.platform for r in rows} == set(order)
        for platform, gid, uid in rows:
            db.add(
                memory(
                    group_id=gid,
                    subject_user_id=uid,
                    memory_key="interest",
                    content=platform,
                )
            )
        await db.commit()

    async def remaining() -> set[str]:
        async with factory() as db:
            return set(await db.scalars(select(memory.content)))

    # Both opt-outs are pending. An acknowledgement on one network must never
    # finish the other conversation, even when the external member ID matches.
    for platform in order:
        assert "确认退出并删除" in await ask(platform, "/Agent隐私 退出")
    assert await remaining() == set(order)
    first, other = order
    assert "已退出本群" in await ask(first, "确认退出并删除")
    assert await remaining() == {other}
    assert "已退出本群" in await ask(other, "确认退出并删除")
    assert not await remaining()

    for platform in order:
        assert "已退出" in await ask(platform, "/Agent隐私 查看")
        assert "已恢复" in await ask(platform, "/Agent隐私 恢复")
        assert "参与中" in await ask(platform, "/Agent隐私 查看")
    assert not await remaining()  # Rejoining does not resurrect either member's data.
