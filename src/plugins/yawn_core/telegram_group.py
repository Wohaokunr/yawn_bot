"""显式开放 Telegram 群核心命令，不启动 QQ matcher 或群聊 Agent。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nonebot.adapters import Event
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.exception import IgnoredException
from nonebot.matcher import Matcher
from nonebot.message import run_preprocessor
from nonebot.plugin import on_message
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session

from . import affinity_store
from .checkin_service import (
    GroupCheckinStatus,
    checkin_overview,
    format_checkin_reply,
    perform_checkin,
)
from .command_access import command_access_for_actor
from .command_catalog import CommandSpec, PluginCommandGroup, register_command_group
from .command_identity import command_storage_ids, require_command_actor
from .data_models.group_feature import GroupFeature
from .help_panel import render_telegram_help
from .permission import (
    can_manage_group,
    check_feature_permission,
    get_feature_display,
    resolve_feature_key,
)
from .platform.command import CommandActor
from .platform.identity import Platform
from .platform.message import IncomingMessage, OutboundText
from .platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
    resolve_telegram_group_actor,
)
from .telegram_private import TELEGRAM_HELP_COMMANDS

_PING = "/yawn_group_ping"
_ADMIN_PING = "/yawn_admin_ping"
_MAX_REPLY_UNITS = 4096
_GROUP_ROUTE_KEY = "_yawn_telegram_group_route"
_UNSUPPORTED_MATCHER = "Matcher did not opt into Telegram group events"
_PLATFORMS = frozenset({Platform.TELEGRAM})
_ACTIONS = {"开启": True, "关闭": False}
_USAGE = "用法：/群管理 开启|关闭 签到|个人信息"


@dataclass(frozen=True, slots=True)
class _Context:
    db: async_scoped_session
    actor: CommandActor
    user_id: int
    group_id: int

    async def status(self) -> GroupCheckinStatus | None:
        rows = await checkin_overview(
            self.db, self.user_id, group_ids=[self.group_id], platform=Platform.TELEGRAM
        )
        return rows[0] if rows else None


def _status_line(row: GroupCheckinStatus | None) -> str:
    if row is None:
        return "本群还没有签到记录。"
    today = "今天已签到" if row.checked_today else "今天还未签到"
    streak = "连签已断" if row.streak_broken else f"连续签到 {row.streak_days} 天"
    return f"{today}，{streak}，累计签到 {row.total_days} 天，当前积分 {row.points}。"


async def _checkin(ctx: _Context, _argument: str) -> str:
    with affinity_store.user_files(ctx.user_id, ctx.actor.sender):
        result = await perform_checkin(
            ctx.db, group_id=ctx.group_id, user_id=ctx.user_id
        )
    await ctx.db.commit()
    return format_checkin_reply(result)


async def _checkin_status(ctx: _Context, _argument: str) -> str:
    return _status_line(await ctx.status())


async def _panel(ctx: _Context, _argument: str) -> str:
    # 群聊公开回复不包含私聊历史、账号 ID、跨群积分或其他用户数据。
    lines = ["你的本群面板"]
    if await check_feature_permission(ctx.user_id, ctx.group_id, "checkin", ctx.db):
        row = await ctx.status()
        lines.append(_status_line(row))
        if row is not None:
            lines.append(f"本群经验：{row.exp}")
    else:
        lines.append("本群签到对你未开启。")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class _FeatureRoute:
    spec: CommandSpec
    handler: Callable[[_Context, str], Awaitable[str]]


_FEATURE_ROUTES = (
    _FeatureRoute(
        CommandSpec(
            "签到",
            "在当前 Telegram 群签到",
            scope="group",
            feature="checkin",
            platforms=_PLATFORMS,
        ),
        _checkin,
    ),
    _FeatureRoute(
        CommandSpec(
            "签到状态",
            "查看自己的本群签到和积分",
            aliases=("我的签到",),
            scope="group",
            feature="checkin",
            platforms=_PLATFORMS,
        ),
        _checkin_status,
    ),
    _FeatureRoute(
        CommandSpec(
            "面板",
            "查看自己的本群文本面板",
            scope="group",
            feature="info",
            platforms=_PLATFORMS,
        ),
        _panel,
    ),
)
_ENABLED_FEATURES = frozenset(route.spec.feature for route in _FEATURE_ROUTES)
_GROUP_COMMANDS = {
    f"/{word}": route
    for route in _FEATURE_ROUTES
    for word in (route.spec.name, *route.spec.aliases)
}
register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_core.telegram_group",
        display_name="Telegram 群功能",
        entrypoint="签到",
        commands=(
            *(route.spec for route in _FEATURE_ROUTES),
            CommandSpec(
                "群管理",
                "查看或开关当前群的签到、个人信息",
                scope="group",
                permission="group_admin",
                help_section="admin",
                platforms=_PLATFORMS,
            ),
        ),
    )
)


@run_preprocessor
async def require_explicit_telegram_group_route(event: Event, matcher: Matcher) -> None:
    """不给通用的 echo/status 等 matcher 意外开放 Telegram 群。"""
    if (
        isinstance(event, GroupMessageEvent)
        and matcher.state.get(_GROUP_ROUTE_KEY) is not True
    ):
        raise IgnoredException(_UNSUPPORTED_MATCHER)


def _request(
    bot: Bot, event: GroupMessageEvent
) -> tuple[IncomingMessage, str, str] | None:
    incoming = incoming_from_telegram(event)
    if incoming is None or incoming.scope != "group":
        return None
    parsed = parse_telegram_command(incoming.text, bot.username)
    if parsed is None or not (
        parsed[0] in {_PING, _ADMIN_PING, "/群管理"}
        or parsed[0] in _GROUP_COMMANDS
        or parsed[0] in TELEGRAM_HELP_COMMANDS
    ):
        return None
    return incoming, parsed[0], parsed[1]


def _is_diagnostic(bot: Bot, event: GroupMessageEvent) -> bool:
    request = _request(bot, event)
    return request is not None and request[1] in {_PING, _ADMIN_PING}


def _is_business(bot: Bot, event: GroupMessageEvent) -> bool:
    request = _request(bot, event)
    return request is not None and request[1] not in {_PING, _ADMIN_PING}


_diagnostics = on_message(
    rule=Rule(_is_diagnostic),
    priority=3,
    block=True,
    state={_GROUP_ROUTE_KEY: True},
)
_group_commands = on_message(
    rule=Rule(_is_business),
    priority=3,
    block=True,
    state={_GROUP_ROUTE_KEY: True},
)


async def _manage(ctx: _Context, argument: str) -> str:
    """仅由已验证的群管命令调用，且只能修改当前群。"""
    parts = argument.split()
    if not parts:
        lines = ["本群功能开关"]
        for feature in ("checkin", "info"):
            row = await ctx.db.get(GroupFeature, (ctx.group_id, feature))
            state = "开启" if row is None or row.enabled else "关闭"
            lines.append(f"{get_feature_display(feature)}：{state}")
        return "\n".join([*lines, _USAGE])
    if len(parts) != 2 or parts[0] not in _ACTIONS:  # noqa: PLR2004
        return _USAGE
    feature = resolve_feature_key(parts[1])
    if feature is None or feature not in _ENABLED_FEATURES:
        return _USAGE
    enabled = _ACTIONS[parts[0]]
    row = await ctx.db.get(GroupFeature, (ctx.group_id, feature))
    if row is None:
        ctx.db.add(
            GroupFeature(group_id=ctx.group_id, feature=feature, enabled=enabled)
        )
    else:
        row.enabled = enabled
    await ctx.db.commit()
    return f"本群已{parts[0]}「{get_feature_display(feature)}」。"


async def _business_reply(
    db: async_scoped_session, actor: CommandActor, name: str, argument: str
) -> str | None:
    if name in TELEGRAM_HELP_COMMANDS:
        return render_telegram_help(
            await command_access_for_actor(actor, db),
            TELEGRAM_HELP_COMMANDS[name],
            argument,
        )
    if name == "/群管理" and not can_manage_group(actor):
        return "只有已验证的本群管理员可以使用 /群管理。"
    user_id, group_id = await command_storage_ids(actor, db)
    if group_id is None:
        return None
    ctx = _Context(db, actor, user_id, group_id)
    if name == "/群管理":
        return await _manage(ctx, argument)
    route = _GROUP_COMMANDS[name]
    feature = route.spec.feature
    if feature is not None and not await check_feature_permission(
        user_id, group_id, feature, db
    ):
        return f"当前会话未开启「{get_feature_display(feature)}」。"
    return await route.handler(ctx, argument)


async def _send(bot: Bot, incoming: IncomingMessage, text: str) -> None:
    if len(text.encode("utf-16-le")) // 2 > _MAX_REPLY_UNITS:
        text = "YawnBot 群聊在线（回复文本过长）。"
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))


@_diagnostics.handle()
async def _handle_diagnostic(bot: Bot, event: GroupMessageEvent) -> None:
    request = _request(bot, event)
    if request is None:
        return
    incoming, name, argument = request
    if name == _PING:
        await _send(bot, incoming, argument or "YawnBot 群聊在线。")
    elif name == _ADMIN_PING:
        actor = await resolve_telegram_group_actor(bot, event)
        if actor is not None and can_manage_group(actor):
            await _send(bot, incoming, "YawnBot 群管权限验证通过。")


@_group_commands.handle()
async def _handle(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session
) -> None:
    request = _request(bot, event)
    if request is None:
        return
    incoming, name, argument = request
    actor = (
        await resolve_telegram_group_actor(bot, event)
        if name == "/群管理" or name in TELEGRAM_HELP_COMMANDS
        else require_command_actor(event)
    )
    if actor is None:
        return
    text = await _business_reply(session, actor, name, argument)
    if text is not None:
        await _send(bot, incoming, text)
