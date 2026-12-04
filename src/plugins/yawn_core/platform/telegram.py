"""将 Telegram 私聊文本映射到平台接口，不开放群聊、媒体或 Agent。"""

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.adapters.telegram.model import LinkPreviewOptions

from .command import CommandActor
from .event_access import command_actor
from .identity import ChatIdentity, IdentityKind, Platform
from .message import IncomingMessage, OutboundText, TextOutbound
from .presence import PresenceProfile, presence_profile


def incoming_from_telegram(event: PrivateMessageEvent) -> IncomingMessage | None:
    """原始 Bot API 文本不受 Telegram 适配器的昵称/提及预处理影响。"""
    # b20 将输入中的 text/caption 消费掉，telegram_model 不总是保留正文。
    # original_message 保留原始消息段；有媒体时即便存在 caption 也不进入文本链路。
    original = event.original_message
    if (
        not original
        or any(not segment.is_text() for segment in original)
        or event.chat.type != "private"
        or event.chat.id != event.from_.id
        or event.from_.id <= 0
        or event.from_.is_bot
    ):
        return None
    text = original.extract_plain_text()
    if not text.strip():
        return None
    sender = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(event.from_.id))
    return IncomingMessage(sender, sender, str(event.message_id), text)


@command_actor.register
def _telegram_actor(event: PrivateMessageEvent) -> CommandActor | None:
    incoming = incoming_from_telegram(event)
    return CommandActor(incoming.sender, incoming.chat) if incoming else None


@presence_profile.register
def _telegram_profile(event: PrivateMessageEvent) -> PresenceProfile | None:
    actor = command_actor(event)
    if actor is None:
        return None
    name = " ".join(filter(None, (event.from_.first_name, event.from_.last_name)))
    return PresenceProfile(actor, nickname=name or event.from_.username)


class TelegramTextOutbound(TextOutbound):
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_text(self, message: OutboundText) -> str:
        target = message.target
        if (
            target.platform is not Platform.TELEGRAM
            or target.kind is not IdentityKind.USER
        ):
            msg = "本阶段只允许向 Telegram 私聊发文本"
            raise ValueError(msg)
        chat_id = int(target.platform_id)
        if chat_id <= 0 or str(chat_id) != target.platform_id:
            msg = "Telegram 私聊 ID 必须是十进制正整数"
            raise ValueError(msg)
        sent = await self._bot.send_message(
            chat_id=chat_id,
            text=message.text,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return str(sent.message_id)
