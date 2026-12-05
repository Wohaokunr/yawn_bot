"""Visual placeholders are isolated to the explicit private-media route."""

from typing import Any

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_transport import _update

__all__ = ["platform", "wire"]


def _visual(
    kind: str,
    *,
    emoji: str = "🐈",
    group: bool = False,
    size: int = 50,
) -> Any:
    from src.yawn_telegram_media_update import parse_media_update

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
        message["document"] = dict(fields, file_name="clip.gif")  # legacy twin
    return parse_media_update(update)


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
    from src.plugins.yawn_core.yawn_agent.telegram_private_media import (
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
    from src.plugins.yawn_core.yawn_agent.telegram_private_media import (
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
