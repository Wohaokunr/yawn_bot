"""公开的 Telegram 送礼：积分、好感及每日次数均只在本群内结算。"""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.sqlite import insert

from .affinity import MAX_AFFINITY, add_local_group_affinity
from .affinity_economy import MAX_COUNT, quote_gift
from .affinity_policy import AffinityPolicy, Gift
from .data_models.bot_group import BotGroup
from .data_models.bot_user import BotUser
from .data_models.checkin_user import CheckinUser
from .data_models.group_gift_receipt import GroupGiftReceipt
from .data_models.user_group import UserGroup
from .platform.identity import Platform

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_scoped_session


@dataclass(frozen=True)
class GroupGiftRequest:
    group: int
    user: int
    message: int
    now: datetime


def _menu(policy: AffinityPolicy) -> str:
    lines = [
        f"{gift.emoji}{gift.name}：{gift.price} 积分（基础价，{gift.min_level}起）"
        for gift in policy.gifts
        if gift.enabled
    ]
    return "\n".join(
        [
            "本群礼物",
            *lines,
            "/送礼 礼物 [数量]：仅扣本群签到积分，仅增加本群好感。",
            "好感最多增加至本群当日上限，已满则不扣分。",
        ]
    )


async def _reserve(
    db: "AsyncSession | async_scoped_session", req: GroupGiftRequest, gift: Gift
) -> bool:
    # SQLite 的首条写语句先取得写锁，再判断当日配额/等级/余额。
    # 同群重投同一消息只处理一次；拒绝的有效请求也保留凭证，避免余额变化后意外扣费。
    member = (
        select(
            UserGroup.group_id,
            literal(req.message),
            UserGroup.user_id,
            literal(req.now.date()),
            literal(gift.key),
            literal(0),
            literal(0),
            literal(0),
        )
        .join(BotUser, BotUser.user_id == UserGroup.user_id)
        .join(BotGroup, BotGroup.group_id == UserGroup.group_id)
        .where(
            UserGroup.group_id == req.group,
            UserGroup.user_id == req.user,
            UserGroup.is_active.is_(True),
            BotUser.platform == Platform.TELEGRAM.value,
            BotGroup.platform == Platform.TELEGRAM.value,
        )
    )
    stmt = (
        insert(GroupGiftReceipt)
        .from_select(
            [
                "group_id",
                "message_id",
                "user_id",
                "day",
                "gift_key",
                "quantity",
                "cost",
                "gain",
            ],
            member,
        )
        .on_conflict_do_nothing(index_elements=["group_id", "message_id"])
        .returning(GroupGiftReceipt.message_id)
    )
    return await db.scalar(stmt) is not None


async def _usage(
    db: "AsyncSession | async_scoped_session", req: GroupGiftRequest
) -> tuple[int, int]:
    used, earned = (
        await db.execute(
            select(
                func.coalesce(func.sum(GroupGiftReceipt.quantity), 0),
                func.coalesce(func.sum(GroupGiftReceipt.gain), 0),
            ).where(
                GroupGiftReceipt.group_id == req.group,
                GroupGiftReceipt.user_id == req.user,
                GroupGiftReceipt.day == req.now.date(),
            )
        )
    ).one()
    return int(used), int(earned)


async def group_gift_offer(
    db: "AsyncSession | async_scoped_session",
    req: GroupGiftRequest,
    policy: AffinityPolicy,
) -> dict[str, Any]:
    """One-unit QQ quotes and actual remaining group allowance, no reservation."""
    from .affinity import level_for
    from .affinity_economy import wallet

    member = await db.get(UserGroup, (req.group, req.user))
    if not policy.enabled or member is None or not member.is_active:
        return {"enabled": False}
    points = member.group_affinity
    level = level_for(points)
    balance = await wallet(db, req.user, eligible_groups=(req.group,))
    used, earned = await _usage(db, req)
    left = max(0, policy.perks(level.name).gift_daily - used)
    capped = earned >= policy.gift_affinity_daily_cap or points >= MAX_AFFINITY
    rows = []
    for gift in policy.gifts:
        if not gift.enabled:
            continue
        quote = quote_gift(gift, points, 1, req.now, policy)
        rows.append(
            {
                "name": gift.name,
                "price_points": quote.cost,
                "unlocked": quote.unlocked,
                "min_level": gift.min_level,
                "favorite": quote.favorite,
                "enough_group_points": balance.total >= quote.cost,
                "can_send_one": bool(
                    left
                    and not capped
                    and quote.unlocked
                    and balance.total >= quote.cost
                ),
            }
        )
    return {
        "enabled": True,
        "scope": "当前群本人",
        "level": level.name,
        "remaining_today": left,
        "capped": capped,
        "gifts": rows,
        "note": "按单件、本群等级和本群签到积分报价，未送礼或扣分。",
    }


def _offer_text(offer: dict[str, Any]) -> str:
    if not offer["enabled"]:
        return "请确认本群成员记录及好感功能。"
    lines = [
        f"本群等级「{offer['level']}」，今日剩余 {offer['remaining_today']} 次。",
        offer["note"],
    ]
    if offer["capped"]:
        lines.append("本群礼物好感已达上限。")
    for row in offer["gifts"]:
        status = "可送" if row["can_send_one"] else "暂不可送"
        if not row["unlocked"]:
            status = f"需{row['min_level']}"
        elif not row["enough_group_points"]:
            status = "本群积分不足"
        favorite = "（今日心仪）" if row["favorite"] else ""
        lines.append(f"· {row['name']}{favorite}：{row['price_points']} 积分，{status}")
    return "\n".join(lines)


async def _settle(
    db: "AsyncSession | async_scoped_session",
    req: GroupGiftRequest,
    gift: Gift,
    count: int,
    policy: AffinityPolicy,
) -> str:
    if not await _reserve(db, req, gift):
        return "本条消息已处理或当前成员不可用，未重复扣分。"
    member = (UserGroup.group_id == req.group, UserGroup.user_id == req.user)
    points = (
        await db.execute(select(UserGroup.group_affinity).where(*member))
    ).scalar_one()
    quote = quote_gift(gift, points, count, req.now, policy)
    if not quote.unlocked:
        return f"本群好感尚未达到「{gift.min_level}」，未扣分。"
    used, earned = await _usage(db, req)
    if used + count > quote.daily_limit:
        return "超过今天在本群的送礼次数，未扣分。"
    gain = min(
        quote.base_gain,
        policy.gift_affinity_daily_cap - earned,
        MAX_AFFINITY - points,
    )
    if gain <= 0:
        return "本群礼物好感已达上限，未扣分。"
    cost = quote.cost
    debit = (
        update(CheckinUser)
        .where(
            CheckinUser.group_id == req.group,
            CheckinUser.user_id == req.user,
            CheckinUser.points >= cost,
        )
        .values(points=CheckinUser.points - cost)
        .returning(CheckinUser.user_id)
    )
    if await db.scalar(debit) is None:
        return "本群签到积分不足或尚未签到，未扣分。"
    await add_local_group_affinity(db, req.group, req.user, gain)
    await db.execute(
        update(GroupGiftReceipt)
        .where(
            GroupGiftReceipt.group_id == req.group,
            GroupGiftReceipt.message_id == req.message,
        )
        .values(cost=cost, gain=gain, quantity=count)
    )
    return (
        f"收到{gift.emoji}{gift.name}×{count}！"
        f"花了 {cost} 本群签到积分，本群好感 +{gain}。"
    )


async def group_gift(
    db: "AsyncSession | async_scoped_session",
    req: GroupGiftRequest,
    argument: str,
    policy: AffinityPolicy,
) -> str:
    """事务由调用方提交。私聊 JSON、全局好感流水、任务奖励不参与本群送礼。"""
    if not policy.enabled:
        return "好感玩法当前未开启。"
    args = argument.split()
    if not args or args == ["资格"]:
        return (
            _offer_text(await group_gift_offer(db, req, policy))
            if args
            else _menu(policy)
        )
    name, *quantities = args
    if len(quantities) > 1 or req.message <= 0:
        return "用法：/送礼 礼物 [数量]"
    raw = quantities[0] if quantities else "1"
    if (
        not raw.isascii()
        or not raw.isdigit()
        or len(raw) > len(str(MAX_COUNT))
        or not 1 <= int(raw) <= MAX_COUNT
    ):
        return f"请输入 1 到 {MAX_COUNT} 的整数数量。"
    gift = policy.gift(name)
    if gift is None or name not in (gift.key, gift.name, gift.emoji):
        return "礼物名称不匹配。/送礼 可查看完整目录。"
    return await _settle(db, req, gift, int(raw), policy)
