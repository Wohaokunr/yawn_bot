"""Cover both SDK sticker input and synthetic mixed private-media projections."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

import pytest
from test_telegram_private_transport import PKG, _update
from test_telegram_private_transport import (
    core as core,  # noqa: PLC0414 - pytest fixture
)

if TYPE_CHECKING:
    from types import ModuleType


@pytest.fixture
def media(core: Any) -> tuple[ModuleType, ModuleType, ModuleType]:  # noqa: ARG001 - bootstrap
    return (
        importlib.import_module(PKG + "platform.telegram_visual_fallback"),
        importlib.import_module(PKG + "platform.message"),
        importlib.import_module(PKG + "platform.telegram"),
    )


@pytest.mark.parametrize(
    ("emoji", "expected"),
    [
        ("🐈", "[未能识别贴纸 🐈]"),
        ("👩‍💻", "[未能识别贴纸 👩‍💻]"),
        ("✌️", "[未能识别贴纸 ✌️]"),
        ("@owner", "[未能识别贴纸]"),
        ("🐈\n/run", "[未能识别贴纸]"),
        (" [link] ", "[未能识别贴纸]"),
        ("🐈" * 33, "[未能识别贴纸]"),
        (None, "[未能识别贴纸]"),
    ],
)
def test_projected_sticker_falls_back_without_echoing_private_fields(
    media: tuple[ModuleType, ModuleType, ModuleType], emoji: str | None, expected: str
) -> None:
    from src.yawn_telegram_media_update import parse_media_update

    fallback, _, telegram = media
    update = _update()
    native = update["message"]
    native.pop("text")
    native["caption"] = "/do_not_echo"
    native["sticker"] = {
        "file_id": "private-file-opaque",
        "file_unique_id": "private-unique",
        "type": "regular",
        "width": 25,
        "height": 25,
        "is_animated": True,
        "is_video": False,
        "emoji": emoji,
    }
    event = parse_media_update(update)
    msg = telegram.incoming_with_attachments_from_telegram(event)
    assert telegram.incoming_from_telegram(event) is None
    assert fallback.telegram_private_visual_fallbacks(
        msg, unresolved_positions=frozenset({0})
    ) == (expected,)


@pytest.mark.parametrize(
    ("site", "scope", "expected"),
    [
        ("telegram", "user", ("[未能识别贴纸 🐈]", "[未能识别动图]")),
        ("telegram", "group", ()),
        ("qq", "user", ()),
    ],
)
def test_only_explicit_unresolved_visuals_in_telegram_private_context(
    media: tuple[ModuleType, ModuleType, ModuleType],
    site: str,
    scope: str,
    expected: tuple[str, ...],
) -> None:
    fallback, types, _ = media
    sender = types.ChatIdentity(types.Platform(site), types.IdentityKind.USER, "123")
    chat = (
        sender
        if scope == "user"
        else types.ChatIdentity(types.Platform(site), types.IdentityKind.GROUP, "-100")
    )
    msg = types.IncomingMessage(
        sender,
        chat,
        "1",
        "do not include this caption",
        attachments=(
            types.Attachment(types.AttachmentKind.STICKER, "resolved"),
            types.Attachment(
                types.AttachmentKind.STICKER, "unresolved", sticker_emoji="🐈"
            ),
            types.Attachment(types.AttachmentKind.ANIMATION, "animation"),
            types.Attachment(types.AttachmentKind.DOCUMENT, "document"),
        ),
    )
    # A boolean or out-of-range index must not choose another item.
    assert (
        fallback.telegram_private_visual_fallbacks(
            msg, unresolved_positions=frozenset({False, 1, 2, 3, 50})
        )
        == expected
    )
