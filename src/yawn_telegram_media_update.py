"""Preserve native attachment metadata removed by the pinned Telegram parser."""

from __future__ import annotations

from typing import Any

from nonebot.adapters.telegram.event import (
    Event,
    GroupMessageEvent,
    PrivateMessageEvent,
)
from nonebot.adapters.telegram.model import Animation, Document, PhotoSize, Video, Voice
from pydantic import TypeAdapter, ValidationError

_MEDIA = {
    "photo": TypeAdapter(list[PhotoSize]),
    "voice": TypeAdapter(Voice),
    "document": TypeAdapter(Document),
    "video": TypeAdapter(Video),
    "animation": TypeAdapter(Animation),
}


def has_native_media(update: dict[str, Any]) -> bool:
    message = update.get("message")
    return isinstance(message, dict) and any(key in message for key in _MEDIA)


def parse_media_update(update: dict[str, Any]) -> Event:
    """Keep only known media fields from the current, non-edited update.

    The SDK immediately turns photo/voice/etc into flat file-ID segments and
    removes those keys from the input before building its typed native model.
    Save just the parsed metadata first; the SDK still owns event routing,
    caption/segment selection, replies and normal input validation.
    """
    message = update.get("message")
    saved: dict[str, object] = {}
    if isinstance(message, dict):
        for key, validator in _MEDIA.items():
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
