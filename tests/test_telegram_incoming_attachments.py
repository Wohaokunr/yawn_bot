"""通过真实 Telegram 更新验证纯元数据映射；不调用 Bot API。"""

import importlib
from types import ModuleType
from typing import Any

import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_private_transport import PKG, _update
from test_telegram_private_transport import (
    core as core,  # noqa: PLC0414 - pytest fixture
)


@pytest.fixture
def mapper(core: Any) -> ModuleType:
    assert core
    return importlib.import_module(PKG + "platform.telegram")


@pytest.mark.parametrize("scope", ["private", "group", "supergroup"])
def test_photo_variants_and_caption_do_not_become_commands(
    mapper: ModuleType, scope: str
) -> None:
    update = _update(text=None, chat_type=scope)
    message = update["message"]
    message["photo"].append(
        {
            "file_id": "large-photo",
            "file_unique_id": "large-unique",
            "width": 200,
            "height": 100,
            "file_size": 256,
        }
    )
    caption = "/yawn_ping Alice @another Alice"
    message["caption"] = caption
    user = {"id": 123, "first_name": "Alice", "is_bot": False}
    message["caption_entities"] = [
        {"type": "text_mention", "offset": 11, "length": 5, "user": user},
        {"type": "mention", "offset": 17, "length": 8},
        {"type": "text_mention", "offset": 26, "length": 5, "user": user},
    ]
    message["reply_to_message"] = dict(
        _update(chat_type=scope)["message"], message_id=4
    )
    message["forward_origin"] = {
        "type": "hidden_user",
        "sender_user_name": "hidden",
        "date": 1,
    }
    event = Event.parse_event(update)
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    assert incoming.text == caption
    assert incoming.scope == ("private" if scope == "private" else "group")
    (attachment,) = incoming.attachments
    assert (attachment.kind.value, attachment.file_id) == ("photo", "large-photo")
    # 上游入站段只保留一个 file_id，不提供大小、MIME 或名称。
    assert (attachment.size_bytes, attachment.mime_type, attachment.file_name) == (
        None,
        None,
        None,
    )
    assert incoming.reply_to_message_id == "4"
    assert incoming.forwarded
    assert incoming.mention_user_ids == ("123",)
    assert mapper.incoming_from_telegram(event) is None
    assert mapper.command_actor(event) is None


@pytest.mark.parametrize("kind", ["voice", "document", "video", "animation"])
def test_media_without_caption(mapper: ModuleType, kind: str) -> None:
    update = _update()
    message = update["message"]
    del message["text"]
    media: dict[str, Any] = {"file_id": "opaque-ID_24", "file_unique_id": "unique"}
    if kind in {"voice", "video", "animation"}:
        media["duration"] = 1
    if kind in {"video", "animation"}:
        media.update(width=4, height=4)
    message[kind] = media
    if kind == "animation":
        # Telegram 同时发送兼容用 document；不能重复计数。
        message["document"] = dict(media)
    event = Event.parse_event(update)
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    assert incoming.text == ""
    assert not incoming.forwarded
    assert incoming.reply_to_message_id is None
    (attachment,) = incoming.attachments
    assert (attachment.kind.value, attachment.file_id) == (kind, "opaque-ID_24")
    assert mapper.incoming_from_telegram(event) is None


@pytest.mark.parametrize(
    ("scope", "change"),
    [
        ("supergroup", {"is_topic_message": True, "message_thread_id": 99}),
        ("group", {"sender_chat": {"id": -42, "type": "channel"}}),
        ("private", {"from": {"id": 100, "first_name": "bot", "is_bot": True}}),
        ("private", {"chat": {"id": 42, "type": "private"}}),
        ("channel", {}),
    ],
)
def test_unsupported_scopes_stay_closed(
    mapper: ModuleType, scope: str, change: dict[str, Any]
) -> None:
    update = _update(text=None, chat_type=scope)
    update["message"].update(change)
    assert (
        mapper.incoming_with_attachments_from_telegram(Event.parse_event(update))
        is None
    )


@pytest.mark.parametrize("file_id", ["https://invalid.example/a", "file:///tmp/a"])
def test_not_a_telegram_file_id(mapper: ModuleType, file_id: str) -> None:
    update = _update(text=None)
    update["message"]["photo"][0]["file_id"] = file_id
    assert (
        mapper.incoming_with_attachments_from_telegram(Event.parse_event(update))
        is None
    )


def test_plain_text_mention_needs_a_user_id_not_just_a_username(
    mapper: ModuleType,
) -> None:
    update = _update(text="Alice @another")
    update["message"]["entities"] = [
        {
            "type": "text_mention",
            "offset": 0,
            "length": 5,
            "user": {"id": 123, "first_name": "Alice", "is_bot": False},
        },
        {"type": "mention", "offset": 6, "length": 8},
    ]
    event = Event.parse_event(update)
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    assert incoming.text == "Alice @another"
    assert incoming.attachments == ()
    assert incoming.mention_user_ids == ("123",)
    assert mapper.incoming_from_telegram(event).text == incoming.text
