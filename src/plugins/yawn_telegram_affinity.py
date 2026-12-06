"""Telegram 私聊面板与好感玩法，以及按本群积分结算的群聊玩法。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from nonebot import on_message, require
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent, PrivateMessageEvent
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

require("yawn_core")

from .yawn_core import affinity, group_quests
from .yawn_core import affinity_bond as bond
from .yawn_core import affinity_commands as ui
from .yawn_core import affinity_economy as economy
from .yawn_core import affinity_perks as perks
from .yawn_core import affinity_store as store
from .yawn_core.affinity_policy import load_policy
from .yawn_core.checkin_service import CHECKIN_TIMEZONE, checkin_overview
from .yawn_core.command_catalog import (
    CommandSpec,
    PluginCommandGroup,
    register_command_group,
)
from .yawn_core.command_identity import command_storage_ids, require_command_actor
from .yawn_core.data_models.bot_user import BotUser
from .yawn_core.data_models.user_group import UserGroup
from .yawn_core.group_affinity_ranking import weekly_group_affinity
from .yawn_core.group_bond import group_relationship_view
from .yawn_core.group_gifts import GroupGiftRequest, group_gift
from .yawn_core.permission import check_feature_permission, require_feature
from .yawn_core.platform.identity import Platform
from .yawn_core.platform.message import OutboundText
from .yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
)
from .yawn_core.telegram_group import _GROUP_ROUTE_KEY
from .yawn_core.telegram_private import _parse_private_command

_MAX_QUANTITY_ARGS = 2
_PLATFORMS = frozenset({Platform.TELEGRAM})


async def _checkin_groups(session: async_scoped_session, user_id: int):
    statuses = await checkin_overview(session, user_id, platform=Platform.TELEGRAM)
    return [
        row
        for row in statuses
        if await check_feature_permission(user_id, row.group_id, "checkin", session)
    ]


@dataclass(frozen=True, slots=True)
class _Context:
    db: async_scoped_session
    user_id: int
    now: datetime
    name: str
    word: str
    argument: str

    async def groups(self) -> tuple[int, ...]:
        return tuple(
            row.group_id for row in await _checkin_groups(self.db, self.user_id)
        )

    async def points(self) -> int:
        return await perks.load_points(self.db, self.user_id)

    async def settled(self) -> str:
        return perks.quest_reply(
            await perks.settle_quests(self.db, self.user_id, now=self.now)
        )

    @property
    def record(self):
        return store.load(self.user_id)


def _extra(text: str, extra: str) -> str:
    return f"{text}\n{extra}" if extra else text


async def _overview(ctx: _Context) -> str:
    extra = await ctx.settled()
    snap = await affinity.snapshot(ctx.db, ctx.user_id, now=ctx.now)
    wallet = await economy.wallet(
        ctx.db, ctx.user_id, eligible_groups=await ctx.groups()
    )
    return _extra(ui.format_overview(snap, ctx.record, wallet, ctx.now), extra)


async def _perks(_ctx: _Context) -> str:
    return ui.format_perk_table()


async def _board(ctx: _Context) -> str:
    # 只合计请求者已加入、允许签到的 Telegram 群中的活跃 Telegram 成员。
    # 不读取其他成员的全局好感、平台 ID、签到余额或私聊历史。
    groups = await ctx.groups()
    total = func.sum(UserGroup.group_affinity)
    rows = (
        await ctx.db.execute(
            select(BotUser.nickname, total)
            .join(UserGroup, UserGroup.user_id == BotUser.user_id)
            .where(
                UserGroup.group_id.in_(groups),
                UserGroup.is_active.is_(True),
                UserGroup.group_affinity > 0,
                BotUser.platform == Platform.TELEGRAM.value,
            )
            .group_by(BotUser.user_id, BotUser.nickname)
            .order_by(total.desc(), BotUser.user_id)
            .limit(10)
        )
    ).all()
    if not rows:
        return "你可签到的 Telegram 群还没有好感排行。"
    return "你可签到的 Telegram 群 · 好感榜\n" + "\n".join(
        f"{rank}. {name or 'Telegram 成员'} · {points} 点"
        for rank, (name, points) in enumerate(rows, 1)
    )


async def _gift(ctx: _Context) -> str:
    args = ctx.argument.split()
    if not args:
        return ui.format_gift_menu(ctx.record, await ctx.points(), ctx.now)
    if len(args) > _MAX_QUANTITY_ARGS:
        return "用法：/送礼 礼物 [数量]"
    result = await economy.send_gift(
        ctx.db,
        ctx.user_id,
        args[0],
        *args[1:],
        eligible_groups=await ctx.groups(),
        now=ctx.now,
    )
    bonus = "，好感涨了" if result.affinity_gain else ""
    text = (
        f"{result.reaction}\n（花了 {result.cost} 积分{bonus}，"
        f"今天还能送 {result.left_today} 次）"
    )
    if result.leveled_up_to:
        text += f"\n🎉 我们的关系升级为「{result.leveled_up_to}」啦！"
    return _extra(text, await ctx.settled())


async def _shop(ctx: _Context) -> str:
    wallet = await economy.wallet(
        ctx.db, ctx.user_id, eligible_groups=await ctx.groups()
    )
    return (
        ui.format_shop(ctx.record, await ctx.points())
        + f"\n你的签到积分：{wallet.total}"
    )


async def _buy(ctx: _Context) -> str:
    args = ctx.argument.split()
    if not args or len(args) > _MAX_QUANTITY_ARGS:
        return "用法：/兑换 道具 [数量]；/好感商店 看清单"
    result = await economy.buy_item(
        ctx.db,
        ctx.user_id,
        args[0],
        *args[1:],
        eligible_groups=await ctx.groups(),
        now=ctx.now,
    )
    return (
        f"兑换成功：{result['item']}×{result['count']}，"
        f"花了 {result['points_spent']} 积分，现在有 {result['have']} 张"
    )


async def _bag(ctx: _Context) -> str:
    view = economy.inventory_view(ctx.record, today=ctx.now.date())
    if not view["items"] and not view["shield_until"] and not view["lucky_today"]:
        return "背包空空的~去 /好感商店 看看"
    lines = ["你的背包：", *(f"· {i['name']}×{i['count']}" for i in view["items"])]
    if view["shield_until"]:
        lines.append(f"🛡️ 好感护盾生效到 {view['shield_until']}")
    if view["lucky_today"]:
        lines.append("🎯 今天下一次签到积分翻倍")
    return "\n".join(lines)


async def _use(ctx: _Context) -> str:
    args = ctx.argument.split()
    if len(args) != 1:
        return "用法：/使用道具 道具名；/背包 查看道具"
    result = await economy.use_item(
        ctx.db, ctx.user_id, args[0], eligible_groups=await ctx.groups(), now=ctx.now
    )
    return ui.format_use_result(result)


async def _quests(ctx: _Context) -> str:
    extra = await ctx.settled()
    view = perks.quests_view(ctx.record, ctx.user_id, ctx.now)
    return _extra(ui.format_quests(view), extra)


async def _nickname(ctx: _Context) -> str:
    if not ctx.argument:
        name = ctx.record.get("nickname")
        return (
            f"现在叫你「{name}」；/叫我 清除 可以取消" if name else "用法：/叫我 小明"
        )
    _ok, text = await ui.set_nickname(ctx.db, ctx.user_id, ctx.argument)
    return text


async def _interact(ctx: _Context) -> str:
    _ok, text, _payload = await ui.do_interact(
        ctx.db, ctx.user_id, ctx.word, group_id=None, name=ctx.name, now=ctx.now
    )
    return text


async def _fortune(ctx: _Context) -> str:
    result = await bond.draw_fortune(ctx.db, ctx.user_id, now=ctx.now)
    extra = await ctx.settled()
    name = perks.nickname_for(ctx.record, await ctx.points()) or ctx.name
    return _extra(bond.format_fortune(result, name), extra)


async def _weekly(ctx: _Context) -> str:
    extra = await ctx.settled()
    view = bond.weekly_view(ctx.record, ctx.user_id, ctx.now)
    return _extra(ui.format_weekly(view), extra)


async def _memories(ctx: _Context) -> str:
    points, record = await ui._with_first_day(ctx.db, ctx.user_id)
    return ui.format_memories(ctx.user_id, points, record, ctx.now)


async def _badges(ctx: _Context) -> str:
    extra = await ctx.settled()
    points, record = await ui._with_first_day(ctx.db, ctx.user_id)
    return _extra(ui.format_badges(ctx.user_id, points, record, ctx.now), extra)


async def _letters(ctx: _Context) -> str:
    # Telegram 没有 QQ 私聊 Agent 的主动投递；本人主动打开时领取待发来信。
    def take(record: dict) -> list[str]:
        name = perks.nickname_for(record, points) or ctx.name
        return bond.take_letters(record, name=name, now=ctx.now)

    points = await ctx.points()
    if any(not row.get("sent") for row in ctx.record.get("letters") or []):
        pending = store.update(ctx.user_id, take)
        if pending:
            return "\n\n".join(f"💌 {text}" for text in pending)
    letters = [
        row["text"]
        for row in ctx.record.get("letters") or []
        if row.get("sent") and row.get("text")
    ]
    if not letters:
        level = load_policy().unlock_level("letter")
        return (
            f"等我们熟到「{level}」，我会给你写第一封信~" if level else "现在还没有信哦"
        )
    return f"💌 {letters[-1]}"


_HANDLERS: dict[str, Callable[[_Context], Awaitable[str]]] = {
    "好感": _overview,
    "好感权益": _perks,
    "好感榜": _board,
    "送礼": _gift,
    "好感商店": _shop,
    "兑换": _buy,
    "背包": _bag,
    "使用道具": _use,
    "好感任务": _quests,
    "叫我": _nickname,
    "击掌": _interact,
    "今日缘分": _fortune,
    "周任务": _weekly,
    "好感回忆": _memories,
    "羁绊徽章": _badges,
    "来信": _letters,
}
_SPECS = tuple(spec for spec in ui.COMMAND_GROUP.commands if spec.name in _HANDLERS)
_COMMANDS = {
    f"/{word}": _HANDLERS[spec.name]
    for spec in _SPECS
    for word in (spec.name, *spec.aliases)
}
_DESCRIPTIONS = {
    "好感榜": "查看你可签到的 Telegram 群中，活跃成员的群好感排行",
    "使用道具": "/使用道具 补签卡（只可补签可签到的 Telegram 群）",
}
register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_telegram_affinity",
        display_name="Telegram 好感",
        entrypoint="好感",
        commands=tuple(
            CommandSpec(
                name=spec.name,
                description=_DESCRIPTIONS.get(spec.name, spec.description),
                aliases=spec.aliases,
                scope="private",
                feature="checkin",
                platforms=_PLATFORMS,
                display_level=spec.display_level,
            )
            for spec in _SPECS
        ),
    )
)
register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_telegram_panel",
        display_name="Telegram 面板",
        entrypoint="面板",
        commands=(
            CommandSpec(
                "面板",
                "查看 Telegram 私聊个人概览",
                scope="private",
                platforms=_PLATFORMS,
            ),
        ),
    )
)


def _is_affinity(event: PrivateMessageEvent, bot: Bot) -> bool:
    req = _parse_private_command(event, bot)
    return req is not None and req.name in _COMMANDS


def _is_panel(event: PrivateMessageEvent, bot: Bot) -> bool:
    req = _parse_private_command(event, bot)
    return req is not None and req.name == "/面板"


_affinity = on_message(rule=Rule(_is_affinity), priority=3, block=True)
_panel = on_message(rule=Rule(_is_panel), priority=3, block=True)


@_affinity.handle()
async def _handle_affinity(
    bot: Bot,
    event: PrivateMessageEvent,
    session: async_scoped_session,
    _perm: None = require_feature("checkin"),  # pyright: ignore[reportArgumentType]
) -> None:
    req = _parse_private_command(event, bot)
    if req is None:
        return
    actor = require_command_actor(event)
    user_id, _ = await command_storage_ids(actor, session)
    ctx = _Context(
        session,
        user_id,
        datetime.now(CHECKIN_TIMEZONE).replace(tzinfo=None),
        event.from_.first_name,
        req.name[1:],
        req.argument,
    )
    with store.user_files(user_id, actor.sender):
        try:
            text = await _COMMANDS[req.name](ctx)
            await session.commit()
        except (economy.EconomyError, bond.BondError) as error:
            await session.rollback()
            text = str(error)
    await TelegramTextOutbound(bot).send_text(
        OutboundText(req.incoming.chat, text[:4096])
    )


@_panel.handle()
async def _handle_panel(
    bot: Bot, event: PrivateMessageEvent, session: async_scoped_session
) -> None:
    req = _parse_private_command(event, bot)
    if req is None:
        return
    actor = require_command_actor(event)
    user_id, _ = await command_storage_ids(actor, session)
    user = await session.get(BotUser, user_id)
    nickname = (user.nickname if user else None) or "Telegram 用户"
    lines = [f"个人面板 · {nickname}", "Telegram 私聊"]
    if await check_feature_permission(user_id, None, "checkin", session):
        groups = await _checkin_groups(session, user_id)
        points = int(user.affinity or 0) if user else 0
        lines.extend(
            (
                f"可签到群：{len(groups)} 个",
                f"累计签到：{sum(row.total_days for row in groups)} 天",
                f"当前签到积分：{sum(row.points for row in groups)}",
                f"好感：{affinity.level_for(points).name} · {points} 点",
                "/签到状态 · /好感 · /背包",
            )
        )
    lines.append("/help 查看可用指令")
    await TelegramTextOutbound(bot).send_text(
        OutboundText(req.incoming.chat, "\n".join(lines))
    )


# 群回复是公开的：只显式注册群内指令，不沿用私聊的全局钱包、
# 个人昵称、个人任务结算、私人回忆、来信和跨群榜单。
# These commands operate on personal state. Group routing must never call
# their private handlers or initiate a DM, even if the sender is identifiable.
_PRIVATE_AFFINITY_HINTS = {
    "背包": "背包是个人资料。请在与 Bot 的私聊发送 /背包。",
    "使用道具": "道具只能在私聊使用。请在与 Bot 的私聊发送 /使用道具 道具名。",
    "来信": "来信是私人内容。请在与 Bot 的私聊发送 /来信。",
}

_GROUP_SPECS = (
    CommandSpec(
        "叫我",
        "设置仅在本群公开互动使用的称呼；/叫我 清除 可取消",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "今日缘分",
        "按北京时间每天查看一支自己的本群签，不加分",
        aliases=("抽签",),
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "击掌",
        "按本群好感解锁互动，不加分，也不计入个人任务",
        aliases=("摸头", "抱抱", "贴贴", "举高高"),
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "好感任务",
        "当天在本群签到可领积分：/好感任务 领取",
        aliases=("每日任务",),
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "周任务",
        "本周在本群签到三天可领积分：/周任务 领取",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "送礼",
        "用本群签到积分送礼，只增加本群好感",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "好感商店",
        "查看基础价格和兑换门槛；折扣按本群好感",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "兑换",
        "用本群签到积分兑换道具到自己的 Telegram 背包",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "好感",
        "查看自己的本群好感",
        aliases=("好感度", "我的好感"),
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "好感回忆",
        "查看自己在本群的首次、最近签到日期和签到天数",
        aliases=("我们的回忆",),
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "羁绊徽章",
        "按自己的本群好感查看关系徽章进度，不领取个人奖励",
        aliases=("徽章",),
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "好感周榜",
        "查看本群本周通过签到和群内送礼获得的好感排行",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "好感榜",
        "查看本群活跃成员的好感排行",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    CommandSpec(
        "好感权益",
        "查看公开的好感等级说明",
        scope="group",
        feature="checkin",
        platforms=_PLATFORMS,
    ),
    *(
        CommandSpec(
            name,
            hint,
            scope="group",
            feature="checkin",
            platforms=_PLATFORMS,
            display_level="advanced",
        )
        for name, hint in _PRIVATE_AFFINITY_HINTS.items()
    ),
)
_GROUP_NAMES = {
    f"/{word}": spec.name
    for spec in _GROUP_SPECS
    for word in (spec.name, *spec.aliases)
}
register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_telegram_group_affinity",
        display_name="Telegram 本群好感",
        entrypoint="好感",
        commands=_GROUP_SPECS,
    )
)


def _group_request(bot: Bot, event: GroupMessageEvent):
    incoming = incoming_from_telegram(event)
    if incoming is None or incoming.scope != "group":
        return None
    parsed = parse_telegram_command(incoming.text, bot.username)
    if parsed is None or parsed[0] not in _GROUP_NAMES:
        return None
    return incoming, _GROUP_NAMES[parsed[0]], parsed[0][1:], parsed[1]


def _is_group_affinity(bot: Bot, event: GroupMessageEvent) -> bool:
    return _group_request(bot, event) is not None


_group_affinity = on_message(
    rule=Rule(_is_group_affinity),
    priority=3,
    block=True,
    state={_GROUP_ROUTE_KEY: True},
)


def _rank_name(nickname: str | None) -> str:
    # 群名片按一行渲染，不能插入额外榜单行；限制总回复长度。
    return " ".join((nickname or "").split())[:64] or "Telegram 成员"


async def _group_board(session: async_scoped_session, group_id: int) -> str:
    rows = (
        await session.execute(
            select(UserGroup.group_nickname, UserGroup.group_affinity)
            .join(BotUser, UserGroup.user_id == BotUser.user_id)
            .where(
                UserGroup.group_id == group_id,
                UserGroup.is_active.is_(True),
                UserGroup.group_affinity > 0,
                BotUser.platform == Platform.TELEGRAM.value,
            )
            .order_by(UserGroup.group_affinity.desc(), UserGroup.user_id)
            .limit(10)
        )
    ).all()
    if not rows:
        return "本群还没有好感排行。"
    return "本群好感榜\n" + "\n".join(
        f"{rank}. {_rank_name(name)} · {points} 点"
        for rank, (name, points) in enumerate(rows, 1)
    )


def _group_shop() -> str:
    policy = load_policy()
    if not policy.enabled:
        return "好感玩法当前未开启。"
    lines = [
        f"· {item.name}：{item.price} 积分（基础价）｜本群好感需达「{item.min_level}」"
        for item in policy.shop
        if item.enabled
    ]
    if not lines:
        return "本群好感商店暂无可兑换道具。"
    return "\n".join(
        [
            "本群好感商店",
            *lines,
            "/兑换 道具 [数量]：仅扣本群积分，道具进入你的 Telegram 背包。"
            "兑换门槛和折扣按本群好感；持有量请私聊查看。",
        ]
    )


async def _group_buy(
    db: async_scoped_session, user_id: int, group_id: int, argument: str
) -> str:
    args = argument.split()
    if not args or len(args) > _MAX_QUANTITY_ARGS:
        return "用法：/兑换 道具 [数量]"
    quantity = args[1] if len(args) == _MAX_QUANTITY_ARGS else "1"
    if (
        not quantity.isascii()
        or not quantity.isdigit()
        or len(quantity) > len(str(economy.MAX_COUNT))
    ):
        return "请输入有效的兑换数量。"
    member = await db.get(UserGroup, (group_id, user_id))
    if member is None or not member.is_active:
        return "暂时找不到你在本群的成员记录。"
    try:
        result = await economy.buy_item(
            db,
            user_id,
            args[0],
            quantity,
            pay_group_id=group_id,
            group_affinity_points=member.group_affinity,
            eligible_groups=(group_id,),
            now=datetime.now(CHECKIN_TIMEZONE).replace(tzinfo=None),
        )
        await db.commit()
    except economy.EconomyError as exc:
        await db.rollback()
        # 领域层的报错可能包含个人等级、余额和持有量，不原样公开。
        return {
            "disabled": "好感玩法当前未开启，未兑换。",
            "points": "本群签到积分不足，未兑换。",
            "level": "本群好感尚未达到该道具的兑换门槛，未兑换。",
        }.get(exc.code, "未兑换。请核对道具和数量；个人持有量请私聊查看。")
    return f"兑换成功：{result['item']}×{result['count']}，已从本群积分结算。"


_PUBLIC_GROUP_VIEWS = {"好感商店": _group_shop, "好感权益": ui.format_perk_table}


async def _send_group_gift(
    db: async_scoped_session, req: GroupGiftRequest, argument: str
) -> str:
    try:
        reply = await group_gift(db, req, argument, load_policy())
        if argument.strip():
            await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        raise
    return reply


async def _group_nickname(  # noqa: PLR0911 - separate membership, policy and input checks
    db: async_scoped_session, member: UserGroup | None, argument: str
) -> str:
    if member is None or not member.is_active:
        return "暂时找不到你在本群的成员记录。"
    argument = argument.strip()
    if argument.casefold() in {"清除", "取消", "clear"}:
        if member.group_affinity_nickname is not None:
            member.group_affinity_nickname = None
            await db.commit()
        return "已清除本群称呼，其他群和私聊不受影响。"
    policy = load_policy()
    if not policy.enabled:
        return "好感玩法当前未开启。"
    if not perks.has_unlock(member.group_affinity, "nickname", policy):
        return "本群尚未解锁专属称呼。/好感权益 可查看各等级说明。"
    if not argument:
        name = ui.clean_nickname(member.group_affinity_nickname or "")
        if name is None:
            return "用法：/叫我 小明；此称呼会在本群公开互动中使用。"
        return f"现在在本群叫你「{name}」。/叫我 清除 可取消。"
    name = ui.clean_nickname(argument)
    if name is None:
        return "这个称呼不适合公开使用，请换一个。"
    if member.group_affinity_nickname != name:
        member.group_affinity_nickname = name
        await db.commit()
    return f"本群专属称呼已设为「{name}」，不会影响其他群和私聊。"


def _group_interact(member: UserGroup | None, word: str, now: datetime) -> str:
    # 个人互动会读取昵称、发全局好感和礼包，并推进跨群任务。公开互动只读本群。
    policy = load_policy()
    if not policy.enabled:
        return "好感互动当前未开启。"
    if member is None or not member.is_active:
        return "暂时找不到你在本群的成员记录。"
    unlock = perks.INTERACT_COMMANDS[word]
    if not perks.has_unlock(member.group_affinity, unlock, policy):
        return "本群尚未解锁这个互动。/好感权益 可查看各等级说明。"
    name = None
    if perks.has_unlock(member.group_affinity, "nickname", policy):
        name = ui.clean_nickname(member.group_affinity_nickname or "")
    reply = perks.interact_reply(unlock, member.user_id, now, name=name or "你")
    return f"{reply}\n（群内互动不加分，不计入个人任务。）"


async def _group_task_activity(
    db: async_scoped_session,
    member: UserGroup | None,
    command: str,
    now: datetime,
    argument: str = "",
) -> str:
    policy = load_policy()
    weekly = command == "周任务"
    if not policy.enabled or not (policy.weekly if weekly else policy.quests).enabled:
        return f"{command}当前未开启。"
    if member is None or not member.is_active:
        return "暂时找不到你在本群的成员记录。"
    argument = argument.strip()
    if argument and argument != "领取":
        return f"用法：/{command}（查看进度）或 /{command} 领取"
    result = await group_quests.checkin_task(
        db,
        member.group_id,
        member.user_id,
        group_quests.WEEKLY if weekly else group_quests.DAILY,
        now.date(),
        claim=bool(argument),
    )
    if argument:
        await db.commit()
    return result


async def _member_affinity_action(
    db: async_scoped_session,
    member: UserGroup | None,
    command: tuple[str, str, str],
) -> str:
    name, word, argument = command
    now = datetime.now(CHECKIN_TIMEZONE).replace(tzinfo=None)
    if name == "叫我":
        return await _group_nickname(db, member, argument)
    if name == "击掌":
        return _group_interact(member, word, now)
    if name in {"好感任务", "周任务"}:
        return await _group_task_activity(db, member, name, now, argument)
    return await group_relationship_view(db, member, name, now.date())


@_group_affinity.handle()
async def _handle_group_affinity(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session
) -> None:
    req = _group_request(bot, event)
    if req is None:
        return
    incoming, name, word, argument = req
    user_id, group_id = await command_storage_ids(require_command_actor(event), session)
    if group_id is None:
        return
    if not await check_feature_permission(user_id, group_id, "checkin", session):
        text = "当前会话未开启「签到」。"
    elif name in _PRIVATE_AFFINITY_HINTS:
        text = _PRIVATE_AFFINITY_HINTS[name]
    elif name == "送礼":
        request = GroupGiftRequest(
            group_id, user_id, event.message_id, datetime.now(CHECKIN_TIMEZONE)
        )
        text = await _send_group_gift(session, request, argument)
    elif name in _PUBLIC_GROUP_VIEWS:
        text = _PUBLIC_GROUP_VIEWS[name]()
    elif name == "兑换":
        with store.user_files(user_id, incoming.sender):
            text = await _group_buy(session, user_id, group_id, argument)
    elif name in {"好感榜", "好感周榜"}:
        text = (
            await _group_board(session, group_id)
            if name == "好感榜"
            else await weekly_group_affinity(
                session, group_id, datetime.now(CHECKIN_TIMEZONE).date()
            )
        )
    else:
        member = await session.get(UserGroup, (group_id, user_id))
        text = await _member_affinity_action(session, member, (name, word, argument))
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))
