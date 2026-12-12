"""本群签到任务：进度来自本群签到历史，只发放本群签到积分。"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.sqlite import insert

from .data_models.checkin_record import CheckinRecord
from .data_models.checkin_user import CheckinUser
from .data_models.group_quest_claim import GroupQuestClaim
from .data_models.user_group import UserGroup

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_scoped_session
    from sqlalchemy.sql.selectable import ScalarSelect


@dataclass(frozen=True)
class CheckinQuest:
    key: str
    days: int
    points: int


DAILY = CheckinQuest("daily_checkin", 1, 2)
WEEKLY = CheckinQuest("weekly_checkin", 3, 5)


def period(quest: CheckinQuest, today: date) -> date:
    return today - timedelta(days=today.weekday()) if quest == WEEKLY else today


def _earned_days(
    group_id: int, user_id: int, start: date, today: date
) -> "ScalarSelect[int]":
    return (
        select(func.count(CheckinRecord.id))
        .where(
            CheckinRecord.group_id == group_id,
            CheckinRecord.user_id == user_id,
            CheckinRecord.checkin_date.between(start, today),
        )
        .scalar_subquery()
    )


async def task_progress(
    db: "AsyncSession | async_scoped_session",
    group_id: int,
    user_id: int,
    quest: CheckinQuest,
    today: date,
) -> tuple[int, int | None]:
    """Read progress and the existing receipt for one member, group and period."""
    start = period(quest, today)
    credited = (
        select(GroupQuestClaim.reward_points)
        .where(
            GroupQuestClaim.group_id == group_id,
            GroupQuestClaim.user_id == user_id,
            GroupQuestClaim.quest_key == quest.key,
            GroupQuestClaim.period_start == start,
        )
        .scalar_subquery()
    )
    count, paid = (
        await db.execute(
            select(_earned_days(group_id, user_id, start, today), credited)
        )
    ).one()
    return int(count or 0), paid


async def checkin_task(  # noqa: PLR0913 - explicit scope, period and action
    db: "AsyncSession | async_scoped_session",
    group_id: int,
    user_id: int,
    quest: CheckinQuest,
    today: date,
    *,
    claim: bool,
) -> str:
    weekly = quest == WEEKLY
    start = period(quest, today)
    days = _earned_days(group_id, user_id, start, today)
    wallet = (CheckinUser.group_id == group_id, CheckinUser.user_id == user_id)
    if claim:
        # 首条写语句同时核对成员、钱包、日期和门槛。SQLite 写锁 + 唯一键
        # 使并发或重投的请求仅一个能插入凭证，并在同一事务中给该钱包加分。
        source = (
            select(
                CheckinUser.group_id,
                CheckinUser.user_id,
                literal(quest.key),
                literal(start),
                literal(quest.points),
            )
            .join(UserGroup)
            .where(*wallet, UserGroup.is_active.is_(True), days >= quest.days)
        )
        receipt = (
            insert(GroupQuestClaim)
            .from_select(
                ["group_id", "user_id", "quest_key", "period_start", "reward_points"],
                source,
            )
            .on_conflict_do_nothing(
                index_elements=["group_id", "user_id", "quest_key", "period_start"]
            )
            .returning(GroupQuestClaim.reward_points)
        )
        paid = await db.scalar(receipt)
        if paid is not None:
            await db.execute(
                update(CheckinUser)
                .where(*wallet)
                .values(points=CheckinUser.points + paid)
            )
            return f"领取成功：+{paid} 本群签到积分。"
    count, credited = await task_progress(db, group_id, user_id, quest, today)
    command = "周任务" if weekly else "好感任务"
    if weekly:
        fact = f"你本周在本群签到 {count} 天。周一到周日累计签到 {quest.days} 天可领取"
    else:
        fact = "你今天已在本群签到。" if count else "你今天还未在本群签到。"
        fact += "当天签到可领取"
    if credited is not None:
        state = f"本期已领取 {credited} 本群签到积分。"
    elif claim and count >= quest.days:
        state = "未发放：请确认本群成员记录及签到积分钱包。"
    else:
        state = (
            "尚未达成。" if count < quest.days else "已达成。"
        ) + f"/{command} 领取"
    return (
        f"{fact} {quest.points} 本群签到积分。{state}\n"
        f"个人任务进度和奖励请私聊 /{command} 查看。"
    )
