"""Telegram 群聊最小命令：验证收发和群管权限，不接入 Agent 或业务群指令。"""

from nonebot.adapters import Event
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.exception import IgnoredException
from nonebot.matcher import Matcher
from nonebot.message import run_preprocessor
from nonebot.plugin import on_message
from nonebot.rule import Rule

from .permission import can_manage_group
from .platform.message import IncomingMessage, OutboundText
from .platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
    resolve_telegram_group_actor,
)

_PING = "/yawn_group_ping"
_ADMIN_PING = "/yawn_admin_ping"
_MAX_REPLY_UNITS = 4096
_GROUP_ROUTE_KEY = "_yawn_telegram_group_route"
_UNSUPPORTED_MATCHER = "Matcher did not opt into Telegram group events"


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
    if parsed is None or parsed[0] not in {_PING, _ADMIN_PING}:
        return None
    return incoming, parsed[0], parsed[1]


def _matches(bot: Bot, event: GroupMessageEvent) -> bool:
    return _request(bot, event) is not None


_group_commands = on_message(
    rule=Rule(_matches),
    priority=3,
    block=True,
    state={_GROUP_ROUTE_KEY: True},
)


@_group_commands.handle()
async def _handle(bot: Bot, event: GroupMessageEvent) -> None:
    request = _request(bot, event)
    if request is None:
        return
    incoming, name, argument = request
    if name == _ADMIN_PING:
        actor = await resolve_telegram_group_actor(bot, event)
        if actor is None or not can_manage_group(actor):
            return
        text = "YawnBot 群管权限验证通过。"
    else:
        text = argument or "YawnBot 群聊在线。"
        if len(text.encode("utf-16-le")) // 2 > _MAX_REPLY_UNITS:
            text = "YawnBot 群聊在线（发送的文本过长）。"
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))
