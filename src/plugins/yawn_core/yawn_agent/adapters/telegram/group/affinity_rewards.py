"""A member previews and confirms one existing group quest reward; no new ledger."""

from __future__ import annotations

import os
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core import group_quests
from src.plugins.yawn_core.affinity_policy import load_policy
from src.plugins.yawn_core.data_models.checkin_user import CheckinUser
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.schedule.hub import confirm_seconds
from src.yawn_telegram_adapter import Adapter

from .capture import group_agent_admission
from .manage import _original, matches_group_preview

if TYPE_CHECKING:
    from datetime import date

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.event import GroupMessageEvent
    from sqlalchemy.ext.asyncio import AsyncSession, async_scoped_session


@dataclass(frozen=True, slots=True)
class _Preview:
    owner_group_bot: tuple[int, int, int]
    quest: group_quests.CheckinQuest
    period: date
    receipt: int
    expires: float


_pending: dict[tuple[str, int, int], _Preview] = {}
_LIMIT = 256


async def _scope(
    bot: Bot,
    event: GroupMessageEvent,
    db: AsyncSession | async_scoped_session,
    quest: group_quests.CheckinQuest,
) -> tuple[int, int, int] | None:
    if (
        os.getenv("TELEGRAM_GROUP_AGENT_CHECKIN_TOOLS") != "1"
        or os.getenv("TELEGRAM_GROUP_AGENT_DIALOGUE") != "1"
        or not isinstance(bot.adapter, Adapter)
        or not bot.adapter.allows_group_dialogue(bot, event.chat.id)
        or event.sender_chat is not None
        or event.from_.is_bot
        or getattr(event, "edit_date", None) is not None
        or (incoming := _original(event)) is None
    ):
        return None
    policy = load_policy()
    if (
        not policy.enabled
        or not (
            policy.weekly if quest == group_quests.WEEKLY else policy.quests
        ).enabled
    ):
        return None
    grant = await group_agent_admission(db, incoming, bot_id=int(bot.self_id))
    if grant is None or not await check_feature_permission(
        grant[0], grant[1], "checkin", db
    ):
        return None
    return grant[:3]


async def _unavailable(
    scope: tuple[int, int, int],
    quest: group_quests.CheckinQuest,
    today: date,
) -> str | None:
    user, group, _ = scope
    async with get_session() as db:
        count, paid = await group_quests.task_progress(db, group, user, quest, today)
        if paid is not None:
            return "本期奖励已经领取。"
        if count < quest.days:
            return "本群签到天数尚未达标，不能领取。"
        if await db.get(CheckinUser, (group, user)) is None:
            return "本群签到积分钱包不存在，未发放。"
    return None


def _remember(key: tuple[str, int, int], preview: _Preview) -> None:
    for stale in [k for k, row in _pending.items() if row.expires <= monotonic()]:
        del _pending[stale]
    if key not in _pending and len(_pending) >= _LIMIT:
        del _pending[next(iter(_pending))]
    previous = _pending.get(key)
    if previous is None or previous.receipt < preview.receipt:
        _pending[key] = preview


async def reward_command(
    bot: Bot,
    event: GroupMessageEvent,
    *,
    name: str,
    confirm: bool,
) -> None:
    quest = {"好感任务": group_quests.DAILY, "周任务": group_quests.WEEKLY}[name]
    if not isinstance(bot.adapter, Adapter):
        return
    adapter = bot.adapter
    key = (bot.self_id, event.chat.id, event.from_.id)
    async with get_session() as db:
        scope = await _scope(bot, event, db, quest)
    if scope is None:
        _pending.pop(key, None)
        return

    async def current() -> bool:
        async with get_session() as db:
            return await _scope(bot, event, db, quest) == scope

    async def say(text: str) -> int | None:
        return await adapter.send_guarded_group_agent_text(
            bot,
            chat_id=event.chat.id,
            text=text,
            before_attempt=current,
            verify_sent_text=True,
        )

    today = now_beijing().date()
    period = group_quests.period(quest, today)
    if not confirm:
        reason = await _unavailable(scope, quest, today)
        if reason:
            await say(reason)
            return
        receipt = await say(
            f"本群{name}：本期始于 {period}，已达到签到 {quest.days} 天的要求。"
            f"确认后领取 {quest.points} 本群签到积分，不影响其他群或私人任务。"
            f"请本人回复这条预览发送 /{name} 确认领取。"
        )
        if receipt is None or receipt <= event.message_id or not await current():
            return
        _remember(
            key,
            _Preview(scope, quest, period, receipt, monotonic() + confirm_seconds()),
        )
        return
    row = _pending.get(key)
    if (
        row is None
        or row.expires <= monotonic()
        or row.owner_group_bot != scope
        or row.quest != quest
        or row.period != period
        or not matches_group_preview(bot, event, row.receipt)
        or getattr(event.reply_to_message, "edit_date", None) is not None
    ):
        await say("没有匹配的本群领奖预览，未发放。请本人回复原预览。")
        return
    del _pending[key]
    result = await _settle(bot, event, row)
    if result:
        await say(result)


async def _settle(bot: Bot, event: GroupMessageEvent, row: _Preview) -> str | None:
    scope = row.owner_group_bot
    user, group, _ = scope
    quest = row.quest
    try:
        async with get_session() as db:
            if await _scope(bot, event, db, quest) != scope:
                return None
            today = now_beijing().date()
            if (
                row.expires <= monotonic()
                or group_quests.period(quest, today) != row.period
            ):
                return None
            # Same atomic receipt + same group wallet as the existing command.
            result = await group_quests.checkin_task(
                db, group, user, quest, today, claim=True
            )
            db.expire_all()
            if (
                await _scope(bot, event, db, quest) != scope
                or row.expires <= monotonic()
                or group_quests.period(quest, now_beijing().date()) != row.period
            ):
                await db.rollback()
                return None
            await db.commit()
    except SQLAlchemyError:
        return "未能确认领取结果；请查看本期任务状态，不会自动重试。"
    return result
