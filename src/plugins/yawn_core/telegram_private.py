"""Telegram 私聊命令路由；不开放群聊、媒体或完整私聊 Agent。"""

from dataclasses import dataclass
from typing import Literal

from nonebot.adapters import Event
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import (
    ChatMemberUpdatedEvent,
    GroupMessageEvent,
    PrivateMessageEvent,
)
from nonebot.adapters.telegram.event import Event as TelegramEvent
from nonebot.exception import IgnoredException
from nonebot.matcher import Matcher, matchers
from nonebot.message import event_preprocessor, run_preprocessor
from nonebot.plugin import on_message
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session
from sqlalchemy.exc import SQLAlchemyError

from .command_access import resolve_command_access_context
from .help_panel import render_telegram_help
from .platform.message import IncomingMessage, OutboundText
from .platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
)
from .telegram_private_access import (
    record_telegram_private_block,
    record_telegram_private_start,
    telegram_private_access_enabled,
    telegram_private_allowed,
)

_IGNORED_UPDATE = "Telegram accepts supported private and group text messages only"
_PING = "/yawn_ping"
TELEGRAM_PRIVATE_PILOT_PRIORITY = 4
TELEGRAM_PRIVATE_PILOT_ROUTE = "_yawn_telegram_private_pilot_route"
_START_REQUIRED = "Telegram private start handled or required"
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
    if isinstance(event, ChatMemberUpdatedEvent) and telegram_private_access_enabled():
        return
    if not isinstance(event, TelegramEvent):
        return
    if isinstance(event, (PrivateMessageEvent, GroupMessageEvent)) and (
        incoming_from_telegram(event) is not None
    ):
        return
    if isinstance(event, PrivateMessageEvent) and any(
        callable(accepts := matcher._default_state.get(TELEGRAM_PRIVATE_PILOT_ROUTE))
        and accepts(event)
        for matcher in matchers.get(TELEGRAM_PRIVATE_PILOT_PRIORITY, [])
    ):
        return
    raise IgnoredException(_IGNORED_UPDATE)


@run_preprocessor
async def restrict_telegram_private_media_route(event: Event, matcher: Matcher) -> None:
    if (
        isinstance(event, PrivateMessageEvent)
        and incoming_from_telegram(event) is None
        and TELEGRAM_PRIVATE_PILOT_ROUTE not in matcher.state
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


async def enforce_telegram_private_start(
    bot: Bot, event: Event, session: async_scoped_session
) -> None:
    if not telegram_private_access_enabled():
        return

    if isinstance(event, ChatMemberUpdatedEvent):
        model = event.telegram_model
        member = event.new_chat_member
        if (
            model is not None
            and model.my_chat_member is not None
            and event.chat.type == "private"
            and member.status == "kicked"
            and str(member.user.id) == bot.self_id
            and event.from_.id == event.chat.id
        ):
            await record_telegram_private_block(
                session, int(bot.self_id), event.chat.id, event.date
            )
        return

    if not isinstance(event, PrivateMessageEvent):
        return
    incoming = incoming_from_telegram(event)
    if incoming is None:
        return
    bot_id, user_id = int(bot.self_id), event.from_.id
    command = parse_telegram_command(incoming.text, bot.username)
    try:
        if command is not None and command[0] == "/start":
            active = await record_telegram_private_start(
                session, bot_id, user_id, event.date
            )
            text = (
                "已开通私聊。发送 /帮助 查看可用功能。"
                if active
                else "暂未开通。解除屏蔽后请重试；如已被撤销，请联系管理员。"
            )
        elif await telegram_private_allowed(session, bot_id, user_id):
            return
        else:
            text = "请先发送 /start 开通私聊。"
    except SQLAlchemyError:
        await session.rollback()
        text = "暂时无法确认私聊资格，请稍后再试。"
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))
    raise IgnoredException(_START_REQUIRED)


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
