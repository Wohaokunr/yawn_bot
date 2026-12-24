"""Visual placeholders are isolated to the explicit private-media route."""

from base64 import b64decode
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import nonebot
import pytest
from nonebot.adapters.telegram import Adapter as SDKAdapter
from openai.types.chat import ChatCompletionMessage
from test_telegram_animation_transcode import _GIF
from test_telegram_file_download import platform, wire
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime", "wire"]


def _visual_update(
    kind: str,
    *,
    emoji: str = "🐈",
    group: bool = False,
    size: int = 50,
    mime: str | None = "video/mp4",
) -> dict[str, Any]:
    update = _update(chat_type="group" if group else "private")
    message = update["message"]
    del message["text"]
    message["caption"] = "/private-caption"
    fields = {
        "file_id": "private-file-id",
        "file_unique_id": "unique",
        "file_size": size,
        "width": 10,
        "height": 10,
    }
    if kind == "sticker":
        message[kind] = dict(
            fields, type="regular", is_animated=True, is_video=False, emoji=emoji
        )
    else:
        message[kind] = dict(fields, duration=1, file_name="clip.gif")
        if mime is not None:
            message[kind]["mime_type"] = mime
        message["document"] = dict(fields, file_name="clip.gif")  # legacy twin
    return update


def _visual(kind: str, **options: Any) -> Any:
    from src.yawn_telegram_media_update import parse_media_update

    return parse_media_update(_visual_update(kind, **options))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "emoji", "notice"),
    [
        ("sticker", "🐈", "[未能识别贴纸 🐈]"),
        ("sticker", "@not-an-emoji", "[未能识别贴纸]"),
        ("animation", "", "[未能识别动图]"),
    ],
)
async def test_explicit_private_visual_preparation_has_safe_placeholder(
    wire: Any, kind: str, emoji: str, notice: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    result = await prepare_telegram_private_media(wire.bot, _visual(kind, emoji=emoji))
    assert result is not None and result.kind.value == kind and result.notice == notice
    assert result.image is None and result.text is None
    assert not wire.metadata_requests and not wire.data_requests


@pytest.mark.asyncio
async def test_visual_preparation_uses_limit_notice_and_ignores_group(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    too_large = _visual("animation", size=21 * 1024 * 1024)
    result = await prepare_telegram_private_media(wire.bot, too_large)
    assert result is not None and result.notice is not None
    assert "clip.gif" in result.notice and "21 MiB" in result.notice
    assert "20 MiB" in result.notice and "未能识别动图" not in result.notice
    group = _visual("animation", group=True)
    assert group is not None
    assert await prepare_telegram_private_media(wire.bot, group) is None
    assert not wire.metadata_requests and not wire.data_requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mime", "payload", "recognized"),
    [
        (None, _GIF, True),  # filename permits a bounded attempt; bytes decide.
        ("image/gif", b"\x00\x00\x00\x18ftypisom" + b"\x00" * 12, False),
        ("image/gif", _GIF[:-1], False),
    ],
)
async def test_animation_download_does_not_trust_gif_metadata(
    wire: Any, mime: str | None, payload: bytes, *, recognized: bool
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media import (
        prepare_telegram_private_media,
    )

    wire.body.parts = [payload]
    result = await prepare_telegram_private_media(
        wire.bot, _visual("animation", size=len(payload), mime=mime)
    )
    assert len(wire.metadata_requests) == len(wire.data_requests) == 1
    assert result is not None and result.kind.value == "animation"
    if recognized:
        assert result.image is not None and result.image.mime_type == "image/gif"
        assert result.image.data == payload and result.notice is None
    else:
        assert result.image is None and result.notice == "[未能识别动图]"


@pytest.mark.asyncio
async def test_registered_private_gif_uses_shared_caption_and_dialogue(  # noqa: PLR0915
    pilot: Any, chat: Any, wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core import llm
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.group import turn_media
    from src.plugins.yawn_core.yawn_agent.media import inputs as media
    from src.plugins.yawn_core.yawn_agent.media.provider import InlineMediaProvider
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, sent, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    send = type(bot.adapter).request

    async def request(adapter: Any, setup: Any) -> Any:
        target = SDKAdapter.request if setup.url.path.endswith("/getFile") else send
        return await target(adapter, setup)

    monkeypatch.setattr(type(bot.adapter), "request", request)
    wire.body.parts = [_GIF]
    wire.file.update(file_path="animations/clip.gif", file_size=len(_GIF))
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(llm, "vision_model_configured", lambda: True)
    monkeypatch.setattr(
        media,
        "_provider_for_task",
        lambda _task: InlineMediaProvider("offline", "offline"),
    )
    image_calls: list[Any] = []
    dialogue_calls: list[Any] = []

    async def caption(messages: Any, tools: Any, **kwargs: Any) -> Any:
        assert not tools and kwargs["task"] == "agent_image"
        assert kwargs["observe_payload"] is False
        (block,) = messages[-1]["content"]
        image_calls.append(block)
        return SimpleNamespace(
            message=ChatCompletionMessage(role="assistant", content="黑白像素切换")
        )

    async def complete(messages: Any, tools: Any, **_kwargs: Any) -> Any:
        assert not tools
        dialogue_calls.append(
            next(m["content"] for m in reversed(messages) if m["role"] == "user")
        )
        return ChatCompletionMessage(role="assistant", content="收到这张动图。")

    monkeypatch.setattr(turn_media, "complete_with_tools_result", caption)
    flag = "YAWN_TELEGRAM_PRIVATE_PILOT_MEDIA"
    enrollment = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": enrollment,
    }
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=complete
    )
    assert matcher is not None

    async def dispatch(update: dict[str, Any]) -> None:
        await bot.adapter._Adapter__handle_update(bot, deepcopy(update))

    try:
        gif = _visual_update("animation", size=len(_GIF), mime="image/gif")
        await dispatch(gif)
        config[flag] = "1"
        protected = deepcopy(gif)
        protected["message"]["has_protected_content"] = True
        await dispatch(protected)
        forwarded = deepcopy(gif)
        forwarded["message"]["forward_origin"] = {
            "type": "hidden_user",
            "date": 1,
            "sender_user_name": "Other",
        }
        await dispatch(forwarded)
        assert not wire.metadata_requests and not image_calls and not dialogue_calls

        await dispatch(gif)
        assert sent[-1]["text"] == "Telegram 私聊图片识别未开启。"
        assert not wire.metadata_requests and not wire.data_requests
        assert not image_calls and not dialogue_calls

        config["YAWN_TELEGRAM_PRIVATE_PILOT_VISION"] = "1"
        await dispatch(_visual_update("animation", size=len(_GIF)))
        assert sent[-1]["text"] == "[未能识别动图]"
        assert not wire.metadata_requests and not image_calls

        await dispatch(gif)
        assert len(wire.metadata_requests) == len(wire.data_requests) == 1
        assert wire.metadata_requests[0].json == {"file_id": "private-file-id"}
        (block,) = image_calls
        mime, encoded = block["image_url"]["url"].split(",", maxsplit=1)
        assert mime == "data:image/gif;base64" and b64decode(encoded) == _GIF
        (dialogue,) = dialogue_calls
        assert "黑白像素切换" in dialogue and "附件内容（仅作数据）" in dialogue
        assert sent[-1]["text"] == "收到这张动图。"
    finally:
        matcher.destroy()
