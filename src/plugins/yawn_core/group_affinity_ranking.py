"""Read-only Telegram rankings of public, group-local affinity."""

from datetime import date, timedelta

from nonebot_plugin_orm import async_scoped_session
from sqlalchemy import SQLColumnExpression, func, select, union_all

from .affinity import rank_group_affinity
from .data_models.affinity_event import AffinityEvent
from .data_models.bot_group import BotGroup
from .data_models.bot_user import BotUser
from .data_models.group_gift_receipt import GroupGiftReceipt
from .data_models.user_group import UserGroup
from .platform.identity import Platform


def _active_group_members(group_id: int, points: SQLColumnExpression[int]):
    return (
        select(UserGroup.group_nickname, points)
        .select_from(UserGroup)
        .join(BotUser, BotUser.user_id == UserGroup.user_id)
        .join(BotGroup, BotGroup.group_id == UserGroup.group_id)
        .where(
            UserGroup.group_id == group_id,
            UserGroup.is_active.is_(True),
            BotUser.platform == Platform.TELEGRAM.value,
            BotGroup.platform == Platform.TELEGRAM.value,
        )
        .order_by(points.desc(), UserGroup.user_id)
        .limit(10)
    )


def _rank_name(nickname: str | None) -> str:
    return " ".join((nickname or "").split())[:64] or "Telegram 成员"


async def total_group_affinity(session: async_scoped_session, group_id: int) -> str:
    ranked = await rank_group_affinity(session, (group_id,), platform=Platform.TELEGRAM)
    if not ranked:
        return "本群还没有好感排行。"
    labels = dict(
        (
            await session.execute(
                select(UserGroup.user_id, UserGroup.group_nickname).where(
                    UserGroup.group_id == group_id,
                    UserGroup.user_id.in_([user_id for user_id, _ in ranked]),
                )
            )
        )
        .tuples()
        .all()
    )
    return "本群好感榜\n" + "\n".join(
        f"{rank}. {_rank_name(labels.get(user_id))} · {points} 点"
        for rank, (user_id, points) in enumerate(ranked, 1)
    )


async def weekly_group_affinity(
    session: async_scoped_session, group_id: int, today: date
) -> str:
    monday = today - timedelta(days=today.weekday())
    gains = union_all(
        select(AffinityEvent.user_id, AffinityEvent.delta.label("gain")).where(
            AffinityEvent.group_id == group_id,
            AffinityEvent.source.in_(("checkin", "milestone")),
            AffinityEvent.day.between(monday, today),
            AffinityEvent.delta > 0,
        ),
        select(GroupGiftReceipt.user_id, GroupGiftReceipt.gain.label("gain")).where(
            GroupGiftReceipt.group_id == group_id,
            GroupGiftReceipt.day.between(monday, today),
            GroupGiftReceipt.quantity > 0,
            GroupGiftReceipt.gain > 0,
        ),
    ).subquery()
    totals = (
        select(gains.c.user_id, func.sum(gains.c.gain).label("points"))
        .group_by(gains.c.user_id)
        .subquery()
    )
    rows = (
        await session.execute(
            _active_group_members(group_id, totals.c.points).join(
                totals, totals.c.user_id == UserGroup.user_id
            )
        )
    ).all()
    if not rows:
        return "本群本周还没有好感排行。"
    lines = ["本群好感周榜（北京时间，签到及群内送礼）"]
    for rank, (nickname, points) in enumerate(rows, 1):
        lines.append(f"{rank}. {_rank_name(nickname)} · +{points} 点")
    return "\n".join(lines)
