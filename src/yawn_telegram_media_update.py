"""Preserve native attachment metadata removed by the pinned Telegram parser."""

from __future__ import annotations

import re
from typing import Any

from nonebot.adapters.telegram.event import (
    Event,
    GroupMessageEvent,
    PrivateMessageEvent,
)
from nonebot.adapters.telegram.model import (
    Animation,
    Audio,
    Document,
    Message,
    PhotoSize,
    Sticker,
    Update,
    Video,
    Voice,
)
from pydantic import TypeAdapter, ValidationError

_MEDIA = {
    "photo": TypeAdapter(list[PhotoSize]),
    "voice": TypeAdapter(Voice),
    "document": TypeAdapter(Document),
    "video": TypeAdapter(Video),
    "animation": TypeAdapter(Animation),
}

_PRIVATE_MEDIA = {
    **_MEDIA,
    "audio": TypeAdapter(Audio),
    "sticker": TypeAdapter(Sticker),
}
_GROUP_QUOTE_MEDIA = {
    kind: _MEDIA[kind] for kind in ("photo", "voice", "document", "animation", "video")
}
GROUP_FILE_IMPORT_REQUEST = re.compile(r"导入(?:这份|这个)群文件[。！!]?$")
GROUP_STICKER_COLLECTION_REQUEST = re.compile(
    r"/?收藏表情[ \t:：]+([^|\r\n]{1,18}(?:\|[^|\r\n]{0,80}(?:\|[^|\r\n]{0,122})?)?)"
)
_EXPORT_MEDIA = {
    kind: _MEDIA[kind] for kind in ("photo", "document", "animation", "video")
}


def _validators(
    message: dict[str, Any], *, group_placeholders: bool = False
) -> dict[str, TypeAdapter[Any]]:
    chat = message.get("chat")
    return (
        _PRIVATE_MEDIA
        if group_placeholders
        or (isinstance(chat, dict) and chat.get("type") == "private")
        else _MEDIA
    )


def _group_quote(message: dict[str, Any]) -> object:
    chat = message.get("chat")
    text = message.get("text")
    if (
        not isinstance(chat, dict)
        or chat.get("type") not in {"group", "supergroup"}
        or not isinstance(text, str)
    ):
        return None
    if GROUP_FILE_IMPORT_REQUEST.search(text.strip()) or (
        "本群" in text
        and text.strip().endswith(("[原图]", "[原语音]", "[原视频]", "[原动图]"))
    ):
        return message.get("reply_to_message")
    match = GROUP_STICKER_COLLECTION_REQUEST.search(text.strip())
    if match is not None and match.end() == len(text.strip()):
        return message.get("reply_to_message")
    words = text.split(maxsplit=2)
    command_and_action = 2
    if (
        len(words) >= command_and_action
        and words[0].partition("@")[0] in {"/定时提醒", "/提醒"}
        and words[1] == "创建"
    ):
        return message.get("reply_to_message")
    return None


def has_native_media(update: dict[str, Any]) -> bool:
    message = update.get("message")
    if not isinstance(message, dict):
        return False
    quote = _group_quote(message)
    return any(key in message for key in _validators(message)) or (
        isinstance(quote, dict) and any(key in quote for key in _GROUP_QUOTE_MEDIA)
    )


def _validated_media(
    message: object, validators: dict[str, TypeAdapter[Any]]
) -> dict[str, object]:
    saved: dict[str, object] = {}
    if isinstance(message, dict):
        for key, validator in validators.items():
            if key in message:
                try:
                    saved[key] = validator.validate_python(message[key], strict=True)
                except ValidationError:
                    continue
    return saved


def parse_media_update(
    update: dict[str, Any], *, group_placeholders: bool = False
) -> Event:
    """Keep only known media fields from the current, non-edited update.

    The SDK immediately turns photo/voice/etc into flat file-ID segments and
    removes those keys from the input before building its typed native model.
    Save just the parsed metadata first; the SDK still owns event routing,
    caption/segment selection, replies and normal input validation.
    """
    message = update.get("message")
    saved = (
        _validated_media(
            message, _validators(message, group_placeholders=group_placeholders)
        )
        if isinstance(message, dict)
        else {}
    )
    quoted = (
        _validated_media(_group_quote(message), _GROUP_QUOTE_MEDIA)
        if isinstance(message, dict)
        else {}
    )
    event = Event.parse_event(update)
    if isinstance(event, (PrivateMessageEvent, GroupMessageEvent)) and saved:
        model = event.telegram_model
        if model is not None and model.message is not None:
            model.message = model.message.model_copy(update=saved)
    if isinstance(event, GroupMessageEvent) and quoted:
        reply = event.reply_to_message
        if isinstance(reply, GroupMessageEvent) and reply.chat.id == event.chat.id:
            _restore_reply_media(event, reply, quoted)
    return event


def _restore_reply_media(
    event: PrivateMessageEvent | GroupMessageEvent,
    reply: PrivateMessageEvent | GroupMessageEvent,
    saved: dict[str, object],
) -> None:
    if event.telegram_model is not None:
        reply.telegram_model = Update(
            update_id=event.telegram_model.update_id,
            message=Message.model_construct(
                message_id=reply.message_id,
                date=reply.date,
                chat=reply.chat,
                from_=reply.from_,
            ).model_copy(update=saved),
        )


def parse_private_attachment_export_update(
    update: dict[str, Any],
    *,
    include_stickers: bool = False,
    original_only: bool = False,
) -> Event:
    """Restore typed metadata for an explicitly requested private attachment."""
    message = update.get("message")
    raw_reply = message.get("reply_to_message") if isinstance(message, dict) else None
    validators = (
        {**_EXPORT_MEDIA, "sticker": _PRIVATE_MEDIA["sticker"]}
        if include_stickers
        else _EXPORT_MEDIA
    )
    # The SDK drops forward_origin when reconstructing a quoted update.
    # Never restore a file reference from a non-original relay source.
    can_reuse = isinstance(raw_reply, dict) and not any(
        raw_reply.get(field)
        for field in (
            "forward_origin",
            "forward_date",
            "forward_from",
            "forward_from_chat",
            "forward_sender_name",
            "has_protected_content",
            "via_bot",
        )
    )
    saved = (
        _validated_media(raw_reply, validators)
        if can_reuse or not original_only
        else {}
    )
    event = Event.parse_event(update)
    if not saved or not isinstance(event, PrivateMessageEvent):
        return event
    reply = event.reply_to_message
    if (
        isinstance(reply, PrivateMessageEvent)
        and reply.chat.id == event.chat.id
        and reply.from_.id == event.from_.id
        and event.telegram_model is not None
    ):
        # Restore only validated media, bound to that exact reply.
        _restore_reply_media(event, reply, saved)
    return event
