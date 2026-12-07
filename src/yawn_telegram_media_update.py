"""Preserve native attachment metadata removed by the pinned Telegram parser."""

from __future__ import annotations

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
    PhotoSize,
    Sticker,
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


def has_native_media(update: dict[str, Any]) -> bool:
    message = update.get("message")
    return isinstance(message, dict) and any(
        key in message for key in _validators(message)
    )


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
    saved: dict[str, object] = {}
    if isinstance(message, dict):
        for key, validator in _validators(
            message, group_placeholders=group_placeholders
        ).items():
            if key in message:
                try:
                    saved[key] = validator.validate_python(message[key], strict=True)
                except ValidationError:
                    continue
    event = Event.parse_event(update)
    if isinstance(event, (PrivateMessageEvent, GroupMessageEvent)) and saved:
        model = event.telegram_model
        if model is not None and model.message is not None:
            model.message = model.message.model_copy(update=saved)
    return event
