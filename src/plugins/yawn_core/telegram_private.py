"""Telegram 私聊命令路由；不开放群聊、媒体或完整私聊 Agent。"""

from dataclasses import dataclass
from typing import Literal

from nonebot.adapters import Event
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import Event as TelegramEvent
from nonebot.adapters.telegram.event import GroupMessageEvent, PrivateMessageEvent
from nonebot.exception import IgnoredException
from nonebot.message import event_preprocessor
from nonebot.plugin import on_message
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session

from .command_access import resolve_command_access_context
from .help_panel import render_telegram_help
from .platform.message import IncomingMessage, OutboundText
from .platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
)

_IGNORED_UPDATE = "Telegram accepts supported private and group text messages only"
_PING = "/yawn_ping"
_MAX_REPLY_TEXT = 4096
_HelpCommand = Literal["help", "actions"]
TELEGRAM_HELP_COMMANDS: dict[str, _HelpCommand] = {
    "/help": "help",
    "/帮助": "help",
    "/命令": "help",
    "/操作": "actions",
    "/当前操作": "actions",
    "/下一步": "actions",
    "/actions": "actions",
}


@dataclass(frozen=True, slots=True)
class _PrivateCommand:
    incoming: IncomingMessage
    name: str
    argument: str


@event_preprocessor
async def filter_unsupported_telegram_updates(event: Event) -> None:
    if isinstance(event, TelegramEvent) and (
        not isinstance(event, (PrivateMessageEvent, GroupMessageEvent))
        or incoming_from_telegram(event) is None
    ):
        raise IgnoredException(_IGNORED_UPDATE)


# 旧集成测试及扩展模块的引用仍指向同一个前置过滤器。
telegram_private_only = filter_unsupported_telegram_updates


def _parse_private_command(
    event: PrivateMessageEvent, bot: Bot
) -> _PrivateCommand | None:
    incoming = incoming_from_telegram(event)
    if incoming is None:
        return None
    parsed = parse_telegram_command(incoming.text, bot.username)
    return _PrivateCommand(incoming, *parsed) if parsed else None


def _is_ping(event: PrivateMessageEvent, bot: Bot) -> bool:
    request = _parse_private_command(event, bot)
    return request is not None and request.name == _PING


def _is_help(event: PrivateMessageEvent, bot: Bot) -> bool:
    request = _parse_private_command(event, bot)
    return request is not None and request.name in TELEGRAM_HELP_COMMANDS


_ping = on_message(rule=Rule(_is_ping), priority=3, block=True)
_help = on_message(rule=Rule(_is_help), priority=3, block=True)


@_ping.handle()
async def _handle_ping(bot: Bot, event: PrivateMessageEvent) -> None:
    request = _parse_private_command(event, bot)
    if request is None or request.name != _PING:
        return
    text = request.argument or "YawnBot 在线"
    if len(text) > _MAX_REPLY_TEXT:
        text = "YawnBot 在线（发送的文本过长）"
    await TelegramTextOutbound(bot).send_text(OutboundText(request.incoming.chat, text))


@_help.handle()
async def _handle_help(
    bot: Bot, event: PrivateMessageEvent, session: async_scoped_session
) -> None:
    request = _parse_private_command(event, bot)
    if request is None:
        return
    command = TELEGRAM_HELP_COMMANDS.get(request.name)
    if command is None:
        return
    context = await resolve_command_access_context(event, session)
    text = render_telegram_help(context, command, request.argument)
    await TelegramTextOutbound(bot).send_text(OutboundText(request.incoming.chat, text))
