"""Verify the native voice response over the existing mock Telegram SDK wire."""

from dataclasses import replace
from typing import Any

import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_media_upload import _message, _success, clock, platform, wire
from test_telegram_private_transport import _update

__all__ = ["clock", "platform", "wire"]

# Single synthetic Ogg BOS page and OpusHead identification packet.
_OGG_HEADER = b"OggS\x00\x02" + b"\x00" * 20 + b"\x01\x13"
_AUDIO = _OGG_HEADER + b"OpusHead\x01\x01" + b"\x00" * 9


@pytest.mark.asyncio
async def test_voice_reply_uses_bound_private_chat_and_native_voice_only(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        voice_delivery,
    )

    outbound, calls, replies = wire
    replies.append(_success(_message(42, 100)))
    event = Event.parse_event(_update())
    assert await voice_delivery.deliver_telegram_private_voice(
        outbound._bot, event, _AUDIO
    ) == ("42",)
    (request,) = calls
    assert request.url.path.endswith("/sendVoice")
    assert request.data == {"chat_id": "100", "voice": "attach://upload0_speech.ogg"}
    assert request.files == [
        ("upload0_speech.ogg", ("upload0_speech.ogg", _AUDIO, None))
    ]


@pytest.mark.asyncio
async def test_voice_delivery_blocks_group_wrong_encoding_and_oversize_before_api(
    wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.platform import capabilities
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        voice_delivery,
    )

    outbound, calls, _ = wire
    group = Event.parse_event(_update(chat_type="group"))
    assert (
        await voice_delivery.deliver_telegram_private_voice(
            outbound._bot, group, _AUDIO
        )
        is None
    )
    event = Event.parse_event(_update())
    for data in (b"", b"RIFFfakeWAVE", _AUDIO[:-1], b"OggSmalformedOpusHead"):
        with pytest.raises(ValueError, match="OGG/Opus"):
            await voice_delivery.deliver_telegram_private_voice(
                outbound._bot, event, data
            )
    with pytest.raises(TypeError, match="不可变"):
        await voice_delivery.deliver_telegram_private_voice(
            outbound._bot, event, bytearray(_AUDIO)
        )
    cap = len(_AUDIO) - 1
    monkeypatch.setattr(
        capabilities,
        "_TELEGRAM",
        replace(capabilities._TELEGRAM, max_other_upload_bytes=cap),
    )
    with pytest.raises(MediaSizeLimitError) as caught:
        await voice_delivery.deliver_telegram_private_voice(
            outbound._bot, event, _AUDIO
        )
    assert caught.value.file_name == "speech.ogg" and caught.value.limit_bytes == cap
    assert not calls
