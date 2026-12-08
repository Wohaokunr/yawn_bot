"""把 Telegram 文本映射到平台接口，群管权限必须向 Bot API 核实。"""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from nonebot import logger
from nonebot.adapters.telegram.event import (
    Event,
    ForumTopicMessageEvent,
    GroupMessageEvent,
    PrivateMessageEvent,
)
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot.adapters.telegram.model import (
    LinkPreviewOptions,
    MessageEntity,
    Sticker,
    User,
)

from .capabilities import MediaKind, platform_capabilities
from .command import CommandActor, GroupRole
from .event_access import command_actor
from .identity import ChatIdentity, IdentityKind, Platform
from .message import (
    Attachment,
    AttachmentKind,
    IncomingMessage,
    OutboundText,
    StickerFormat,
    TextOutbound,
)
from .presence import PresenceProfile, presence_profile
from .telegram_cq import telegram_cq_plain_text
from .telegram_markdown import telegram_markdown_html_chunks

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from typing import Literal

    from nonebot.adapters.onebot.v11 import Message as OneBotMessage
    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.model import (
        Animation,
        Audio,
        Document,
        Message,
        PhotoSize,
        Video,
        Voice,
    )

    _NativeMedia = Animation | Audio | Document | PhotoSize | Sticker | Video | Voice

_TelegramTextEvent = PrivateMessageEvent | GroupMessageEvent
_ROLE_TIMEOUT = 5.0
_LAST_BASIC_MULTILINGUAL_CODE_POINT = 0xFFFF
_ROLE_MAP = {"creator": GroupRole.OWNER, "administrator": GroupRole.ADMIN}


def _identities(event: _TelegramTextEvent) -> tuple[ChatIdentity, ChatIdentity] | None:
    if event.from_.id <= 0 or event.from_.is_bot:
        return None
    sender = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(event.from_.id))
    if isinstance(event, PrivateMessageEvent):
        if event.chat.type != "private" or event.chat.id != event.from_.id:
            return None
        chat = sender
    elif (
        isinstance(event, ForumTopicMessageEvent)
        or event.chat.type not in {"group", "supergroup"}
        or event.chat.id >= 0
        or event.sender_chat is not None
    ):
        return None
    else:
        chat = ChatIdentity(Platform.TELEGRAM, IdentityKind.GROUP, str(event.chat.id))
    return sender, chat


def incoming_from_telegram(event: _TelegramTextEvent) -> IncomingMessage | None:
    """使用原始文本段；不接收匿名发言、Bot 消息、媒体和论坛话题。"""
    original = event.original_message
    if not original or any(not segment.is_text() for segment in original):
        return None
    text = original.extract_plain_text()
    identities = _identities(event)
    if identities is None or not text.strip():
        return None
    sender, chat = identities
    return IncomingMessage(sender, chat, str(event.message_id), text)


_MEDIA_KINDS = {kind.value: kind for kind in AttachmentKind}
_FILE_ID = re.compile(r"[A-Za-z0-9_-]+")
_MIME = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]{0,63}/[A-Za-z0-9][A-Za-z0-9+._-]{0,63}")
_MAX_FILE_NAME = 120
_MAX_STICKER_EMOJI = 32


def _safe_file_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if (
        name in {"", ".", ".."}
        or len(name) > _MAX_FILE_NAME
        or not name.isprintable()
        or any(char in name for char in "/\\:")
    ):
        return None
    return name


def _native_media(
    native: Message, kind: AttachmentKind, file_id: str
) -> _NativeMedia | None:
    if kind is AttachmentKind.PHOTO:
        return next(
            (photo for photo in native.photo or () if photo.file_id == file_id), None
        )
    media = {
        AttachmentKind.VOICE: native.voice,
        AttachmentKind.AUDIO: native.audio,
        AttachmentKind.STICKER: native.sticker,
        AttachmentKind.DOCUMENT: native.document,
        AttachmentKind.VIDEO: native.video,
        AttachmentKind.ANIMATION: native.animation,
    }.get(kind)
    return media if media is not None and media.file_id == file_id else None


def _sticker_format(media: Sticker) -> StickerFormat | None:
    if media.is_animated and media.is_video:
        return None
    if media.is_animated:
        return "animated"
    return "video" if media.is_video else "static"


def _sticker_emoji(media: Sticker) -> str | None:
    # ZWJ is part of valid emoji sequences; never forward control characters.
    value = media.emoji
    if (
        not value
        or len(value) > _MAX_STICKER_EMOJI
        or not value.replace("\u200d", "").isprintable()
    ):
        return None
    return value


def _media_metadata(
    event: _TelegramTextEvent, native: Message | None, *, group_placeholders: bool
) -> tuple[Attachment, ...]:
    # 原生段决定附件种类和 ID；只从同一条更新补充同一种类、同 ID 的字段。
    result = []
    for segment in event.original_message:
        kind = _MEDIA_KINDS.get(segment.type)
        file_id = segment.data.get("file")
        if not kind or not isinstance(file_id, str) or not _FILE_ID.fullmatch(file_id):
            continue
        if (
            kind in {AttachmentKind.AUDIO, AttachmentKind.STICKER}
            and not isinstance(event, PrivateMessageEvent)
            and not group_placeholders
        ):
            continue
        media = _native_media(native, kind, file_id) if native is not None else None
        size = media.file_size if media is not None else None
        mime = getattr(media, "mime_type", None)
        result.append(
            Attachment(
                kind=kind,
                file_id=file_id,
                size_bytes=size if type(size) is int and size >= 0 else None,
                mime_type=mime
                if isinstance(mime, str) and _MIME.fullmatch(mime)
                else None,
                file_name=_safe_file_name(getattr(media, "file_name", None)),
                sticker_format=_sticker_format(media)
                if isinstance(media, Sticker)
                else None,
                sticker_emoji=_sticker_emoji(media)
                if isinstance(media, Sticker)
                else None,
            )
        )
    return tuple(result)


def _mentions(event: _TelegramTextEvent) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(user.id)
            for segment in event.original_message
            if segment.type == "text_mention"
            and isinstance(user := segment.data.get("user"), User)
            and user.id > 0
        )
    )


def native_message_from_telegram(event: _TelegramTextEvent) -> Message | None:
    """Only trust metadata bound to this sender, chat and message."""
    update = event.telegram_model
    native = update.message if update is not None else None
    if native is not None and (
        native.message_id != event.message_id
        or native.chat.id != event.chat.id
        or native.from_ is None
        or native.from_.id != event.from_.id
    ):
        native = None
    return native


_REMINDER_MEDIA = {
    AttachmentKind.PHOTO: MediaKind.PHOTO,
    AttachmentKind.VOICE: MediaKind.VOICE,
    AttachmentKind.DOCUMENT: MediaKind.DOCUMENT,
}


def reminder_reply_attachment(event: GroupMessageEvent) -> Attachment | None:
    """Read only a media reference in the quoted message of this exact group."""
    reply = event.reply_to_message
    if reply is None or all(segment.is_text() for segment in reply.original_message):
        return None
    if (
        not isinstance(reply, GroupMessageEvent)
        or isinstance(reply, ForumTopicMessageEvent)
        or reply.chat.id != event.chat.id
        or reply.has_protected_content
    ):
        msg = "只能添加当前群可转发的图片、语音或文件。"
        raise ValueError(msg)
    quoted = native_message_from_telegram(reply)
    attachments = _media_metadata(reply, quoted, group_placeholders=True)
    if len(attachments) != 1 or attachments[0].kind not in _REMINDER_MEDIA:
        msg = "只能添加一张图片、一条语音或一个文件。"
        raise ValueError(msg)
    attachment = attachments[0]
    limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
        _REMINDER_MEDIA[attachment.kind]
    )
    if attachment.size_bytes is None:
        msg = "无法确认附件大小，请重新发送附件后再创建提醒。"
        raise ValueError(msg)
    if limit is not None and attachment.size_bytes > limit:
        msg = f"附件超过 {limit // (1024 * 1024)} MiB，请换小一点的附件。"
        raise ValueError(msg)
    return attachment


def incoming_with_attachments_from_telegram(
    event: Event, *, group_placeholders: bool = False
) -> IncomingMessage | None:
    """仅供显式读取元数据；说明文字不是命令，不会触发下载或 API 调用。"""
    if not isinstance(event, (PrivateMessageEvent, GroupMessageEvent)):
        return None
    identities = _identities(event)
    if identities is None:
        return None
    original = event.original_message
    native = native_message_from_telegram(event)
    attachments = _media_metadata(event, native, group_placeholders=group_placeholders)
    text = original.extract_plain_text()
    if not attachments and (
        not text.strip() or any(not segment.is_text() for segment in original)
    ):
        return None
    forwarded = event.forward_date is not None or (
        native is not None and native.forward_origin is not None
    )
    reply = event.reply_to_message
    return IncomingMessage(
        *identities,
        message_id=str(event.message_id),
        text=text,
        attachments=attachments,
        reply_to_message_id=str(reply.message_id)
        if reply is not None and reply.chat.id == event.chat.id
        else None,
        forwarded=forwarded,
        mention_user_ids=_mentions(event),
    )


def parse_telegram_command(
    text: str, bot_username: str | None
) -> tuple[str, str] | None:
    """仅匹配完整命令头，忽略显式发给其他 Bot 的命令。"""
    words = text.split(maxsplit=1)
    if not words or not words[0].startswith("/"):
        return None
    name, separator, recipient = words[0].lower().partition("@")
    if separator and (not bot_username or recipient != bot_username.lower()):
        return None
    return name, words[1] if len(words) > 1 else ""


@command_actor.register(PrivateMessageEvent)
@command_actor.register(GroupMessageEvent)
def _telegram_actor(event: _TelegramTextEvent) -> CommandActor | None:
    incoming = incoming_from_telegram(event)
    return CommandActor(incoming.sender, incoming.chat) if incoming else None


@presence_profile.register(PrivateMessageEvent)
@presence_profile.register(GroupMessageEvent)
def _telegram_profile(event: _TelegramTextEvent) -> PresenceProfile | None:
    actor = command_actor(event)
    if actor is None:
        return None
    name = " ".join(filter(None, (event.from_.first_name, event.from_.last_name)))
    return PresenceProfile(
        actor,
        nickname=name or event.from_.username,
        group_name=event.chat.title if actor.scope == "group" else None,
    )


async def resolve_telegram_group_actor(
    bot: Bot, event: GroupMessageEvent
) -> CommandActor | None:
    """群管命令按当前 Bot API 判断角色，不信任事件或数据库里的角色字段。"""
    actor = command_actor(event)
    if actor is None or actor.scope != "group":
        return None
    uid = int(actor.sender.platform_id)
    try:
        member = await asyncio.wait_for(
            bot.get_chat_member(chat_id=int(actor.chat.platform_id), user_id=uid),
            timeout=_ROLE_TIMEOUT,
        )
    except Exception:  # noqa: BLE001 - 网络/解码异常不得提升群角色
        logger.debug("Telegram 群角色查询失败，按普通成员处理")
        return actor
    if member.user.id != uid:
        return actor
    return replace(actor, group_role=_ROLE_MAP.get(member.status, GroupRole.MEMBER))


def _plain_text_chunks(text: str) -> tuple[str, ...]:
    """Plan lossless plain-text chunks, before the first call to Telegram."""
    limit = platform_capabilities(Platform.TELEGRAM).max_text_utf16_units
    if limit is None:
        msg = "Telegram 未声明出站文字上限"
        raise RuntimeError(msg)
    # Validate every code point before a partial send can occur.
    text.encode("utf-16-le")
    chunks = []
    start = 0
    while start < len(text):
        end = start
        units = 0
        line_end = start
        while end < len(text):
            width = 2 if ord(text[end]) > _LAST_BASIC_MULTILINGUAL_CODE_POINT else 1
            if units + width > limit:
                break
            units += width
            end += 1
            if text[end - 1] == "\n" and units >= limit // 2:
                line_end = end
        if end < len(text) and start < line_end < end and text[start:line_end].strip():
            end = line_end
        chunks.append(text[start:end])
        start = end
    return tuple(chunks)


def _outbound_chat_id(target: ChatIdentity) -> int:
    if target.platform is not Platform.TELEGRAM:
        msg = "Telegram Bot 只允许发送到 Telegram 目标"
        raise ValueError(msg)
    chat_id = int(target.platform_id)
    valid_sign = chat_id > 0 if target.kind is IdentityKind.USER else chat_id < 0
    if not valid_sign or str(chat_id) != target.platform_id:
        msg = "Telegram 目标 ID 格式与会话类型不匹配"
        raise ValueError(msg)
    return chat_id


class TelegramTextOutbound(TextOutbound):
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_text(self, message: OutboundText) -> str:
        sent = await self._bot.send_message(
            chat_id=_outbound_chat_id(message.target),
            text=message.text,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return str(sent.message_id)

    async def send_group_reminder(
        self,
        message: OutboundText,
        *,
        pin: bool,
        mentions: list[tuple[int, int, int]] | None = None,
        attachment: Attachment | None = None,
    ) -> None:
        if message.target.kind is not IdentityKind.GROUP:
            msg = "Telegram 提醒须发送到群聊"
            raise ValueError(msg)
        chat_id = _outbound_chat_id(message.target)
        entities = await self._reminder_member_entities(chat_id, mentions or [])
        if entities:
            sent = await self._bot.send_message(
                chat_id=chat_id,
                text=message.text,
                entities=entities,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            message_id = str(sent.message_id)
        else:
            message_id = await self.send_text(message)
        if attachment is not None:
            await self._send_group_reminder_attachment(
                message.target, chat_id, attachment
            )
        if not pin:
            return
        try:
            await self._bot.pin_chat_message(
                chat_id=_outbound_chat_id(message.target),
                message_id=int(message_id),
            )
        except TelegramAdapterException:
            # 已送达的定时提醒不能因为置顶失败被判为未发送或重发。
            await self._group_reminder_warning(
                message.target, "提醒已发送，但未能置顶，请检查 Bot 的置顶权限。"
            )

    async def _send_group_reminder_attachment(
        self, target: ChatIdentity, chat_id: int, attachment: Attachment
    ) -> None:
        try:
            if attachment.kind is AttachmentKind.PHOTO:
                await self._bot.send_photo(chat_id=chat_id, photo=attachment.file_id)
            elif attachment.kind is AttachmentKind.VOICE:
                await self._bot.send_voice(chat_id=chat_id, voice=attachment.file_id)
            elif attachment.kind is AttachmentKind.DOCUMENT:
                await self._bot.send_document(
                    chat_id=chat_id, document=attachment.file_id
                )
        except TelegramAdapterException:
            await self._group_reminder_warning(
                target, "提醒正文已发送，但附件无法发送，请检查附件和 Bot 权限。"
            )

    async def _group_reminder_warning(self, target: ChatIdentity, warning: str) -> None:
        try:
            await self.send_text(OutboundText(target, warning))
        except TelegramAdapterException:
            logger.warning(warning)

    async def _reminder_member_entities(
        self, chat_id: int, mentions: list[tuple[int, int, int]]
    ) -> list[MessageEntity]:
        entities = []
        members: dict[int, User | None] = {}
        for offset, length, user_id in mentions:
            if user_id not in members:
                try:
                    member = await self._bot.get_chat_member(
                        chat_id=chat_id, user_id=user_id
                    )
                except TelegramAdapterException:
                    members[user_id] = None
                else:
                    members[user_id] = (
                        member.user
                        if member.user.id == user_id
                        and member.status not in {"left", "kicked"}
                        and getattr(member, "is_member", True)
                        else None
                    )
            user = members[user_id]
            if user is not None:
                entities.append(
                    MessageEntity(
                        type="text_mention", offset=offset, length=length, user=user
                    )
                )
        return entities

    async def send_guarded_private_text(
        self,
        message: OutboundText,
        *,
        before_attempt: Callable[[], Awaitable[bool]],
    ) -> str:
        """Send one private plain-text message without fallback or partial chunks."""
        if len(_plain_text_chunks(message.text)) != 1:
            msg = "Guarded delivery requires one private text"
            raise ValueError(msg)
        return await self._send_guarded_private_chunk(
            message.target, message.text, before_attempt=before_attempt
        )

    async def _send_guarded_private_chunk(
        self,
        target: ChatIdentity,
        text: str,
        *,
        before_attempt: Callable[[], Awaitable[bool]],
        parse_mode: Literal["HTML"] | None = None,
    ) -> str:
        from src.yawn_telegram_adapter import Adapter

        if target.kind is not IdentityKind.USER or not isinstance(
            self._bot.adapter, Adapter
        ):
            msg = "Guarded delivery requires one private text and the paced adapter"
            raise ValueError(msg)
        return await self._bot.adapter.send_guarded_private_text(
            self._bot,
            chat_id=_outbound_chat_id(target),
            text=text,
            before_attempt=before_attempt,
            parse_mode=parse_mode,
        )

    async def send_plain_text_chunks(self, message: OutboundText) -> tuple[str, ...]:
        """Send one opt-in plain reply in order, using normal per-chat pacing.

        No parse mode or replay of already-sent parts; an error stops the
        remaining parts. Existing single-message callers keep their contract.
        """
        parts = tuple(
            replace(message, text=part) for part in _plain_text_chunks(message.text)
        )
        return tuple([await self.send_text(part) for part in parts])

    async def send_private_cq_text(
        self, target: ChatIdentity, source: str | OneBotMessage
    ) -> tuple[str, ...]:
        """Render an explicit legacy reply as text, never as a Telegram mention."""
        _outbound_chat_id(target)
        if target.kind is not IdentityKind.USER:
            msg = "Telegram CQ 文本出站仅支持私聊"
            raise ValueError(msg)
        text = telegram_cq_plain_text(source)
        if not text.strip():
            return ()
        return await self.send_plain_text_chunks(OutboundText(target, text))

    async def send_private_markdown(
        self,
        message: OutboundText,
        *,
        before_attempt: Callable[[], Awaitable[bool]] | None = None,
    ) -> tuple[str, ...]:
        """Send a private reply with the supported Markdown block formatting.

        Fall back to plain chunks only before attempting delivery. Exceptions
        propagate after a send attempt so uncertain outcomes cannot duplicate
        a reply. No existing caller is switched to HTML.
        """
        chat_id = _outbound_chat_id(message.target)
        if message.target.kind is not IdentityKind.USER:
            msg = "Telegram Markdown 出站仅支持私聊"
            raise ValueError(msg)
        chunks = telegram_markdown_html_chunks(message.text)
        if before_attempt is not None:
            parse_mode = None if chunks is None else "HTML"
            parts = _plain_text_chunks(message.text) if chunks is None else chunks
            return tuple(
                [
                    await self._send_guarded_private_chunk(
                        message.target,
                        chunk,
                        before_attempt=before_attempt,
                        parse_mode=parse_mode,
                    )
                    for chunk in parts
                ]
            )
        if chunks is None:
            return await self.send_plain_text_chunks(message)
        ids: list[str] = []
        for chunk in chunks:
            sent = await self._bot.send_message(
                chat_id=chat_id,
                text=chunk,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            ids.append(str(sent.message_id))
        return tuple(ids)
