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


def _parse_media_update(update: dict[str, Any]) -> Event:
    from src.yawn_telegram_media_update import parse_media_update

    return parse_media_update(update)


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
    event = _parse_media_update(update)
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    assert incoming.text == caption
    assert incoming.scope == ("private" if scope == "private" else "group")
    (attachment,) = incoming.attachments
    assert (attachment.kind.value, attachment.file_id) == ("photo", "large-photo")
    # 尺寸必须对应适配器选定的同一个 file_id。
    assert (attachment.size_bytes, attachment.mime_type, attachment.file_name) == (
        256,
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
    media: dict[str, Any] = {
        "file_id": "opaque-ID_24",
        "file_unique_id": "unique",
        "file_size": 256,
        "mime_type": "application/octet-stream",
        "file_name": "附件.bin",
    }
    if kind in {"voice", "video", "animation"}:
        media["duration"] = 1
    if kind in {"video", "animation"}:
        media.update(width=4, height=4)
    message[kind] = media
    if kind == "animation":
        # Telegram 同时发送兼容用 document；不能重复计数。
        message["document"] = dict(media)
    event = _parse_media_update(update)
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    assert incoming.text == ""
    assert not incoming.forwarded
    assert incoming.reply_to_message_id is None
    (attachment,) = incoming.attachments
    assert (attachment.kind.value, attachment.file_id) == (kind, "opaque-ID_24")
    assert attachment.size_bytes == 256  # noqa: PLR2004
    assert attachment.mime_type == "application/octet-stream"
    assert attachment.file_name == (None if kind == "voice" else "附件.bin")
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
        mapper.incoming_with_attachments_from_telegram(_parse_media_update(update))
        is None
    )


@pytest.mark.parametrize("file_id", ["https://invalid.example/a", "file:///tmp/a"])
def test_not_a_telegram_file_id(mapper: ModuleType, file_id: str) -> None:
    update = _update(text=None)
    update["message"]["photo"][0]["file_id"] = file_id
    assert (
        mapper.incoming_with_attachments_from_telegram(_parse_media_update(update))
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
    event = _parse_media_update(update)
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    assert incoming.text == "Alice @another"
    assert incoming.attachments == ()
    assert incoming.mention_user_ids == ("123",)
    assert mapper.incoming_from_telegram(event).text == incoming.text


@pytest.mark.parametrize("field", ["file_id", "message_id", "chat_id", "sender_id"])
def test_mismatched_native_metadata_is_not_transferred(
    mapper: ModuleType, field: str
) -> None:
    update = _update()
    message = update["message"]
    del message["text"]
    message["document"] = {
        "file_id": "correct-id",
        "file_unique_id": "unique",
        "file_size": 777,
        "file_name": "wrong-in-this-case.txt",
    }
    event = _parse_media_update(update)
    native = event.telegram_model.message
    assert native is not None
    if field == "file_id":
        assert native.document is not None
        native.document.file_id = "other-id"
    elif field == "message_id":
        native.message_id += 1
    elif field == "chat_id":
        native.chat.id += 1
    else:
        assert native.from_ is not None
        native.from_.id += 1
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    (attachment,) = incoming.attachments
    assert attachment.file_id == "correct-id"
    assert (attachment.size_bytes, attachment.file_name) == (None, None)


def test_bad_names_mime_and_sizes_are_discarded(mapper: ModuleType) -> None:
    update = _update()
    message = update["message"]
    del message["text"]
    message["document"] = {
        "file_id": "opaque-ID_24",
        "file_unique_id": "unique",
        "file_size": -1,
        "file_name": "/private/filename",
        "mime_type": "text/plain; evil=true",
    }
    incoming = mapper.incoming_with_attachments_from_telegram(
        _parse_media_update(update)
    )
    (attachment,) = incoming.attachments
    assert (attachment.size_bytes, attachment.file_name, attachment.mime_type) == (
        None,
        None,
        None,
    )


def test_unextended_sdk_events_remain_usable_without_metadata(
    mapper: ModuleType,
) -> None:
    event = Event.parse_event(_update(text=None))
    incoming = mapper.incoming_with_attachments_from_telegram(event)
    (attachment,) = incoming.attachments
    assert attachment.size_bytes is None
    assert mapper.incoming_from_telegram(event) is None


def _private_media_update(kind: str, scope: str = "private") -> dict[str, Any]:
    update = _update(text=None, chat_type=scope)
    msg = update["message"]
    del msg["photo"]
    media: dict[str, Any] = {
        "file_id": f"synthetic-{kind}",
        "file_unique_id": "unique",
        "file_size": 172,
    }
    if kind == "audio":
        media.update(duration=1, file_name="song.ogg", mime_type="audio/ogg")
    else:
        media.update(
            type="regular",
            width=16,
            height=16,
            is_animated=False,
            is_video=False,
            emoji="🐈",
        )
    msg[kind] = media
    return update


@pytest.mark.parametrize("kind", ["audio", "sticker"])
@pytest.mark.parametrize("scope", ["group", "supergroup"])
def test_new_media_is_private_only(mapper: ModuleType, kind: str, scope: str) -> None:
    from src.yawn_telegram_media_update import has_native_media

    update = _private_media_update(kind, scope)
    assert not has_native_media(update)
    event = Event.parse_event(update)
    assert mapper.incoming_with_attachments_from_telegram(event) is None
    assert mapper.incoming_from_telegram(event) is None
    assert mapper.command_actor(event) is None


@pytest.mark.parametrize(
    ("animated", "video", "expected"),
    [
        (False, False, "static"),
        (True, False, "animated"),
        (False, True, "video"),
        (True, True, None),
    ],
)
def test_sticker_format_comes_from_native_flags_not_the_id(
    mapper: ModuleType, *, animated: bool, video: bool, expected: str | None
) -> None:
    update = _private_media_update("sticker")
    media = update["message"]["sticker"]
    media.update(is_animated=animated, is_video=video, emoji="👩‍💻")
    del media["file_size"]
    event = _parse_media_update(update)
    (attachment,) = mapper.incoming_with_attachments_from_telegram(event).attachments
    assert (attachment.sticker_format, attachment.sticker_emoji) == (expected, "👩‍💻")
    assert (attachment.size_bytes, attachment.file_name, attachment.mime_type) == (
        None,
        None,
        None,
    )
    assert mapper.command_actor(event) is None


@pytest.mark.parametrize("kind", ["audio", "sticker"])
def test_new_media_without_matching_native_metadata_stays_unknown(
    mapper: ModuleType, kind: str
) -> None:
    update = _private_media_update(kind)
    event = _parse_media_update(update)
    getattr(event.telegram_model.message, kind).file_id = "not-this-file"
    (attachment,) = mapper.incoming_with_attachments_from_telegram(event).attachments
    assert (attachment.kind.value, attachment.file_id) == (kind, f"synthetic-{kind}")
    assert (
        attachment.size_bytes,
        attachment.file_name,
        attachment.mime_type,
        attachment.sticker_format,
        attachment.sticker_emoji,
    ) == (None,) * 5


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["photo", "audio", "sticker"])
@pytest.mark.parametrize("ingress", ["webhook", "polling"])
async def test_bound_adapter_preserves_metadata_through_both_upstream_ingress_paths(  # noqa: PLR0915 - exercise both entrypoints with shared assertions
    mapper: ModuleType, monkeypatch: pytest.MonkeyPatch, ingress: str, kind: str
) -> None:
    import asyncio
    import json
    from http import HTTPStatus

    from nonebot.adapters.telegram import Bot
    from nonebot.adapters.telegram.config import AdapterConfig, BotConfig
    from nonebot.drivers import Request, Response

    from src.yawn_telegram_adapter import Adapter

    adapter = object.__new__(Adapter)
    bot = Bot(adapter, "12", config=BotConfig(token="12:synthetic"))
    adapter.bots = {bot.self_id: bot}
    adapter.adapter_config = AdapterConfig()
    delivered = asyncio.Event()
    seen = []
    pending: asyncio.Task[None] | None = None

    async def capture(_bot: Bot, event: Event) -> None:
        seen.append(event)
        delivered.set()

    monkeypatch.setattr(Bot, "handle_event", capture)
    update = _update(text=None)
    if kind == "photo":
        update["message"]["photo"][0]["file_size"] = 172
    else:
        update = _private_media_update(kind)

    if ingress == "webhook":
        response = await adapter.handle_http(
            Request(
                "POST",
                "https://unused.invalid/telegram",
                headers={"X-Telegram-Bot-Api-Secret-Token": bot.secret_token},
                content=json.dumps(update).encode(),
            )
        )
        assert response.status_code == HTTPStatus.NO_CONTENT
    else:
        polls = iter(([update], [update]))

        async def fetch(request: Request) -> Response:
            assert request.url.path.endswith("/getUpdates")
            if batch := next(polls, None):
                return Response(
                    200, content=json.dumps({"ok": True, "result": batch}).encode()
                )
            await asyncio.Event().wait()
            raise AssertionError

        async def setup(_adapter: Adapter, _bot: Bot) -> None:
            return None

        monkeypatch.setattr(adapter, "request", fetch)
        monkeypatch.setattr(Adapter, "_Adapter__bot_pre_setup", setup)
        monkeypatch.setattr(Adapter, "bot_connect", lambda *_: None)
        pending = asyncio.create_task(adapter.poll(bot))
    try:
        await asyncio.wait_for(delivered.wait(), timeout=3)
        (event,) = seen
        projected = mapper.incoming_with_attachments_from_telegram(event)
        (attachment,) = projected.attachments
        assert attachment.kind.value == kind
        assert attachment.file_id == f"synthetic-{kind}"
        assert attachment.size_bytes == 172  # noqa: PLR2004
        if kind == "audio":
            assert (attachment.file_name, attachment.mime_type) == (
                "song.ogg",
                "audio/ogg",
            )
        elif kind == "sticker":
            assert (attachment.sticker_format, attachment.sticker_emoji) == (
                "static",
                "🐈",
            )
            assert attachment.mime_type is None
        assert mapper.command_actor(event) is None
        assert mapper.incoming_from_telegram(event) is None
    finally:
        if pending:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
