"""Use synthetic generated GIF and the stubbed SDK wire; never deliver live."""

import shutil
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram.event import Event
from nonebot.adapters.telegram.exception import NetworkError
from test_telegram_animation_transcode import _GIF
from test_telegram_media_upload import _message, _success, clock, platform, wire
from test_telegram_private_transport import _update

__all__ = ["clock", "platform", "wire"]

_MP4 = b"\x00\x00\x00\x18ftypisom"


@pytest.fixture
def flow(platform: Any) -> Any:  # noqa: ARG001 - bootstrap
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        generated_animation_delivery as telegram_generated_animation_delivery,
    )

    return telegram_generated_animation_delivery


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["unavailable", "failed", "timed_out"])
async def test_preflight_conversion_failure_sends_unchanged_document_then_notice(
    flow: Any,
    wire: Any,
    monkeypatch: pytest.MonkeyPatch,
    status: Literal["unavailable", "failed", "timed_out"],
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.animation_transcode import (
        TelegramAnimationConversion,
    )

    gif = _GIF
    converter = AsyncMock(return_value=TelegramAnimationConversion(status))
    monkeypatch.setattr(flow, "transcode_telegram_generated_gif", converter)
    outbound, calls, replies = wire
    replies.extend([_success(_message(7, 100)), _success(_message(8, 100))])
    assert await flow.deliver_telegram_generated_animation(
        outbound._bot, Event.parse_event(_update()), gif
    ) == ("7", "8")
    upload, notice = calls
    assert upload.url.path.endswith("/sendDocument")
    assert upload.data["chat_id"] == "100"
    assert upload.files[0][1][1] == gif
    assert notice.url.path.endswith("/sendMessage")
    assert notice.json["chat_id"] == "100"
    assert "原始 GIF" in notice.json["text"]
    converter.assert_awaited_once_with(gif)


@pytest.mark.asyncio
async def test_native_animation_success_never_sends_document_or_notice(
    flow: Any, wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.animation_transcode import (
        TelegramAnimationConversion,
    )

    monkeypatch.setattr(
        flow,
        "transcode_telegram_generated_gif",
        AsyncMock(return_value=TelegramAnimationConversion("ok", _MP4)),
    )
    outbound, calls, replies = wire
    replies.append(_success(_message(7, 100)))
    assert await flow.deliver_telegram_generated_animation(
        outbound._bot, Event.parse_event(_update()), _GIF
    ) == ("7",)
    (upload,) = calls
    assert upload.url.path.endswith("/sendAnimation") and upload.files[0][1][1] == _MP4


@pytest.mark.asyncio
async def test_oversize_and_unsupported_use_notice_without_upload(
    flow: Any, wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.platform import capabilities

    monkeypatch.setattr(
        capabilities,
        "_TELEGRAM",
        replace(capabilities._TELEGRAM, max_other_upload_bytes=50),
    )
    outbound, calls, replies = wire
    replies.extend([_success(_message(7, 100)), _success(_message(8, 100))])
    event = Event.parse_event(_update())
    assert await flow.deliver_telegram_generated_animation(
        outbound._bot, event, _GIF
    ) == ("7",)
    assert await flow.deliver_telegram_generated_animation(
        outbound._bot, event, b"not gif"
    ) == ("8",)
    assert all(call.url.path.endswith("/sendMessage") for call in calls)
    assert "上限" in calls[0].json["text"]
    assert "未发送附件" in calls[1].json["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [True, False])
async def test_uncertain_upload_is_never_replayed(
    flow: Any, wire: Any, monkeypatch: pytest.MonkeyPatch, *, native: bool
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.animation_transcode import (
        TelegramAnimationConversion,
    )

    converted = (
        TelegramAnimationConversion("ok", _MP4)
        if native
        else TelegramAnimationConversion("failed")
    )
    converter = AsyncMock(return_value=converted)
    monkeypatch.setattr(flow, "transcode_telegram_generated_gif", converter)
    outbound, _, _ = wire
    paths: list[str] = []

    async def fail(_adapter: TelegramAdapter, request: Any) -> None:
        paths.append(request.url.path)
        raise TimeoutError

    monkeypatch.setattr(TelegramAdapter, "request", fail)
    group = Event.parse_event(_update(chat_type="group"))
    assert (
        await flow.deliver_telegram_generated_animation(outbound._bot, group, _GIF)
        is None
    )
    converter.assert_not_awaited()
    with pytest.raises(NetworkError):
        await flow.deliver_telegram_generated_animation(
            outbound._bot, Event.parse_event(_update()), _GIF
        )
    (path,) = paths
    assert path.endswith("/sendAnimation" if native else "/sendDocument")


@pytest.mark.asyncio
async def test_oversize_conversion_output_never_falls_back_to_a_file(
    flow: Any, wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.platform import capabilities
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.animation_transcode import (
        TelegramAnimationConversion,
    )

    gif = _GIF
    limit = len(gif) + 1
    monkeypatch.setattr(
        capabilities,
        "_TELEGRAM",
        replace(capabilities._TELEGRAM, max_other_upload_bytes=limit),
    )
    monkeypatch.setattr(
        flow,
        "transcode_telegram_generated_gif",
        AsyncMock(
            return_value=TelegramAnimationConversion("too_large", size_bytes=limit + 1)
        ),
    )
    outbound, calls, replies = wire
    replies.append(_success(_message(7, 100)))
    assert await flow.deliver_telegram_generated_animation(
        outbound._bot, Event.parse_event(_update()), gif
    ) == ("7",)
    (notice,) = calls
    assert notice.url.path.endswith("/sendMessage")
    assert f"{limit + 1} 字节" in notice.json["text"]
    assert f"{limit} 字节" in notice.json["text"]


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="optional ffmpeg absent")
async def test_real_encoded_mp4_reaches_animation_request(flow: Any, wire: Any) -> None:
    outbound, calls, replies = wire
    replies.append(_success(_message(7, 100)))
    assert await flow.deliver_telegram_generated_animation(
        outbound._bot, Event.parse_event(_update()), _GIF
    ) == ("7",)
    (upload,) = calls
    assert upload.url.path.endswith("/sendAnimation")
    assert upload.data["chat_id"] == "100"
    assert upload.files[0][1][1][4:8] == b"ftyp"
