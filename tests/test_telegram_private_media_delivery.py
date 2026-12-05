"""Use the existing fake Telegram wire to assert native private sends."""

import json
from dataclasses import replace
from typing import Any

import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_media_upload import _message, _success, clock, platform, wire
from test_telegram_private_transport import _update

__all__ = ["clock", "platform", "wire"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["photo", "document", "video", "animation"])
async def test_private_attachment_sends_native_method(wire: Any, kind: str) -> None:
    from src.plugins.yawn_core.platform.capabilities import MediaKind
    from src.plugins.yawn_core.yawn_agent.telegram_private_media_delivery import (
        TelegramPrivateMediaFile,
        deliver_telegram_private_media,
    )

    outbound, calls, replies = wire
    replies.append(_success(_message(42, 100)))
    event = Event.parse_event(_update())
    files = (TelegramPrivateMediaFile(MediaKind(kind), "report.bin", b"abc"),)
    assert await deliver_telegram_private_media(outbound._bot, event, files) == ("42",)
    (request,) = calls
    assert request.url.path.endswith("/send" + kind.capitalize())
    assert request.data == {"chat_id": "100", kind: "attach://upload0_report.bin"}


@pytest.mark.asyncio
async def test_private_album_sends_one_native_group_in_order(wire: Any) -> None:
    from src.plugins.yawn_core.platform.capabilities import MediaKind
    from src.plugins.yawn_core.yawn_agent.telegram_private_media_delivery import (
        TelegramPrivateMediaFile,
        deliver_telegram_private_media,
    )

    outbound, calls, replies = wire
    replies.append(_success([_message(21, 100), _message(22, 100)]))
    files = (
        TelegramPrivateMediaFile(MediaKind.PHOTO, "a.jpg", b"ab"),
        TelegramPrivateMediaFile(MediaKind.VIDEO, "b.mp4", b"cd"),
    )
    event = Event.parse_event(_update())
    assert await deliver_telegram_private_media(outbound._bot, event, files) == (
        "21",
        "22",
    )
    (request,) = calls
    assert request.url.path.endswith("/sendMediaGroup")
    assert request.data["chat_id"] == "100"
    assert [item["type"] for item in json.loads(request.data["media"])] == [
        "photo",
        "video",
    ]
    assert [part[1][1] for part in request.files] == [b"ab", b"cd"]


@pytest.mark.asyncio
async def test_delivery_rejects_group_unsafe_types_and_partial_album(
    wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.platform import capabilities
    from src.plugins.yawn_core.platform.capabilities import MediaKind
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
    from src.plugins.yawn_core.yawn_agent.telegram_private_media_delivery import (
        TelegramPrivateMediaFile,
        deliver_telegram_private_media,
    )

    outbound, calls, _ = wire
    event = Event.parse_event(_update())
    group = Event.parse_event(_update(chat_type="group"))
    photo = TelegramPrivateMediaFile(MediaKind.PHOTO, "small.jpg", b"ab")
    video = TelegramPrivateMediaFile(MediaKind.VIDEO, "large.mp4", b"abcd")
    doc = TelegramPrivateMediaFile(MediaKind.DOCUMENT, "a.txt", b"ab")
    assert await deliver_telegram_private_media(outbound._bot, group, (photo,)) is None
    with pytest.raises(ValueError):
        await deliver_telegram_private_media(outbound._bot, event, (photo, doc))
    with pytest.raises(ValueError):
        TelegramPrivateMediaFile(MediaKind.VOICE, "raw.wav", b"ab")
    with pytest.raises(TypeError):
        TelegramPrivateMediaFile(MediaKind.PHOTO, "photo.png", "/tmp/private.png")
    monkeypatch.setattr(
        capabilities,
        "_TELEGRAM",
        replace(capabilities._TELEGRAM, max_other_upload_bytes=3),
    )
    with pytest.raises(MediaSizeLimitError) as error:
        await deliver_telegram_private_media(outbound._bot, event, (photo, video))
    assert (error.value.file_name, error.value.size_bytes, error.value.limit_bytes) == (
        "large.mp4",
        4,
        3,
    )
    assert not calls
