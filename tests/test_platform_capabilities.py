"""平台能力是静态协议约束，不能把 Telegram 的上限施加给 QQ。"""

import importlib
from types import ModuleType
from typing import Any

import pytest
from test_platform_identity import platform

__all__ = ["platform"]


@pytest.fixture(scope="module")
def catalog(platform: Any) -> ModuleType:
    return importlib.import_module(f"{platform.__name__}.capabilities")


@pytest.mark.parametrize(
    ("kind", "mib"),
    [("photo", 10), ("voice", 50), ("document", 50), ("video", 50), ("animation", 50)],
)
def test_telegram_media_limits(catalog: ModuleType, kind: str, mib: int) -> None:
    capabilities = catalog.platform_capabilities(catalog.Platform.TELEGRAM)
    media = catalog.MediaKind(kind)
    assert capabilities.supports_media(media)
    assert capabilities.max_upload_bytes(media) == mib * 1024 * 1024


def test_telegram_common_limits(catalog: ModuleType) -> None:
    caps = catalog.platform_capabilities(catalog.Platform.TELEGRAM)
    group = importlib.import_module("src.plugins.yawn_core.telegram_group")
    assert caps.max_text_utf16_units == group._MAX_REPLY_UNITS
    assert caps.max_download_bytes == 20 * 1024 * 1024
    assert caps.album_item_range == (2, 10)
    assert not caps.supports_media("photo")
    with pytest.raises(ValueError, match="发送方式"):
        caps.max_upload_bytes("unexpected")


def test_qq_does_not_inherit_telegram_limits(catalog: ModuleType) -> None:
    caps = catalog.platform_capabilities(catalog.Platform.QQ)
    assert {kind.value for kind in caps.media_kinds} == {
        "photo",
        "voice",
        "document",
        "video",
        "animation",
    }
    assert all(caps.max_upload_bytes(kind) is None for kind in caps.media_kinds)
    assert caps.max_text_utf16_units is None
    assert caps.max_download_bytes is None
    assert caps.album_item_range is None


@pytest.mark.parametrize("invalid", ["qq", "telegram", "unknown", None])
def test_invalid_platform_never_falls_back(
    catalog: ModuleType, invalid: object
) -> None:
    with pytest.raises(ValueError, match="未知平台"):
        catalog.platform_capabilities(invalid)


@pytest.mark.parametrize(
    ("names", "supported"),
    [
        ([], False),
        (["photo"], False),
        (["photo", "video"], True),
        (["video"] * 10, True),
        (["video"] * 11, False),
        (["document", "document"], True),
        (["photo", "document"], False),
        (["voice", "voice"], False),
        (["animation", "photo"], False),
    ],
)
def test_native_album_capability_matches_platform(
    catalog: ModuleType, names: list[str], *, supported: bool
) -> None:
    kinds = tuple(map(catalog.MediaKind, names))
    assert (
        catalog.platform_capabilities(catalog.Platform.TELEGRAM).supports_album(kinds)
        is supported
    )
    assert not catalog.platform_capabilities(catalog.Platform.QQ).supports_album(kinds)


def test_album_does_not_accept_bare_strings(catalog: ModuleType) -> None:
    caps = catalog.platform_capabilities(catalog.Platform.TELEGRAM)
    assert not caps.supports_album(("photo", "video"))
