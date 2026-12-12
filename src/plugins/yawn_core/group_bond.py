"""Read-only relationship views whose facts belong to one group member."""

from datetime import date

from nonebot_plugin_orm import async_scoped_session
from sqlalchemy import func, select

from .affinity import LEVELS, level_for
from .affinity_bond import BADGE_BY_KEY, badge_progress, group_fortune_text
from .affinity_policy import load_policy
from .data_models.checkin_record import CheckinRecord
from .data_models.group_gift_receipt import GroupGiftReceipt
from .data_models.user_group import UserGroup


async def group_relationship_view(
    session: async_scoped_session, member: UserGroup | None, command: str, today: date
) -> str:
    if command == "好感":
        points = member.group_affinity if member and member.is_active else 0
        level = level_for(points)
        next_level = (
            f"下一级：{level.next_name}。" if level.next_name else "已是最高等级。"
        )
        return f"你的本群好感：{points} 点。本群等级：{level.name}。{next_level}"
    policy = load_policy()
    enabled = {
        "好感回忆": policy.moments.enabled,
        "羁绊徽章": policy.badges_enabled,
        "今日缘分": policy.fortune.enabled,
    }
    if not enabled[command] or not policy.enabled:
        return f"{command}当前未开启。"
    if member is None or not member.is_active:
        return "暂时找不到你在本群的成员记录。"
    if command == "今日缘分":
        return group_fortune_text(member.group_id, member.user_id, today)
    if command == "羁绊徽章":
        # Only group facts; do not open the personal badge store or grant items.
        points = max(0, member.group_affinity)
        lines = ["你的本群关系徽章（仅展示当前进度，不发奖）"]
        floors = {name: floor for floor, name in LEVELS}
        for key, level in (("friend", "朋友"), ("best", "挚友")):
            badge = BADGE_BY_KEY[key]
            target = floors[level]
            status = "已达成" if points >= target else f"{points}/{target} 点"
            lines.append(f"{badge.emoji} {badge.name}：{status}")
        gifts = await session.scalar(
            select(func.coalesce(func.sum(GroupGiftReceipt.quantity), 0)).where(
                GroupGiftReceipt.group_id == member.group_id,
                GroupGiftReceipt.user_id == member.user_id,
                GroupGiftReceipt.day <= today,
            )
        )
        progress = badge_progress(
            {
                "gift_totals": {"group": gifts},
                "nickname": member.group_affinity_nickname,
            },
            points,
            today,
        )
        for key in ("first_gift", "gift_lover", "nickname"):
            badge = BADGE_BY_KEY[key]
            current, target = progress[key]
            status = "已达成" if current >= target else f"{current}/{target}"
            lines.append(f"{badge.emoji} {badge.name}：{status}")
        return "\n".join(lines)

    # Never load personal moments or free-form event notes into a group response.
    first, last, count = (
        await session.execute(
            select(
                func.min(CheckinRecord.checkin_date),
                func.max(CheckinRecord.checkin_date),
                func.count(CheckinRecord.id),
            ).where(
                CheckinRecord.group_id == member.group_id,
                CheckinRecord.user_id == member.user_id,
                CheckinRecord.checkin_date <= today,
            )
        )
    ).one()
    return (
        f"你的本群签到回忆：共 {count} 天。\n首次签到：{first}；最近签到：{last}。"
        if count
        else "你在本群还没有签到回忆。"
    )
