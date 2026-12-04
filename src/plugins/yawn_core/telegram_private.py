"""Telegram M1 的私聊文本联通入口，暂不启用完整私聊 Agent。"""

from nonebot.adapters import Event
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import Event as TelegramEvent
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.exception import IgnoredException
from nonebot.message import event_preprocessor
from nonebot.plugin import on_message
from nonebot.rule import Rule

from .platform.message import OutboundText
from .platform.telegram import TelegramTextOutbound, incoming_from_telegram

_IGNORED_UPDATE = "Telegram M1 only accepts private text messages"
_PING = "/yawn_ping"
_MAX_REPLY_TEXT = 4096


@event_preprocessor
async def telegram_private_only(event: Event) -> None:
    if isinstance(event, TelegramEvent) and (
        not isinstance(event, PrivateMessageEvent)
        or incoming_from_telegram(event) is None
    ):
        raise IgnoredException(_IGNORED_UPDATE)


def _ping_text(event: PrivateMessageEvent, bot: Bot) -> str | None:
    incoming = incoming_from_telegram(event)
    if incoming is None:
        return None
    words = incoming.text.split(maxsplit=1)
    if not words:
        return None
    command, *arguments = words
    if command.lower() != _PING and (
        not bot.username or command.lower() != f"{_PING}@{bot.username.lower()}"
    ):
        return None
    text = arguments[0] if arguments else "YawnBot 在线"
    return text if len(text) <= _MAX_REPLY_TEXT else "YawnBot 在线（发送的文本过长）"


def _is_ping(event: PrivateMessageEvent, bot: Bot) -> bool:
    return _ping_text(event, bot) is not None


_ping = on_message(rule=Rule(_is_ping), priority=3, block=True)


@_ping.handle()
async def _handle_ping(bot: Bot, event: PrivateMessageEvent) -> None:
    incoming = incoming_from_telegram(event)
    text = _ping_text(event, bot)
    if incoming is not None and text is not None:
        await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))
