"""Media planning and user-visible size errors without opening any files."""

import importlib
from typing import Any

import pytest
from test_platform_identity import platform

__all__ = ["platform"]

_MIB = 1024 * 1024
_DL_LIMIT = 20 * _MIB


@pytest.fixture
def modules(platform: Any) -> tuple[Any, Any, Any]:
    return (
        platform,
        importlib.import_module(f"{platform.__name__}.outbound"),
        importlib.import_module(f"{platform.__name__}.capabilities").MediaKind,
    )


@pytest.mark.parametrize(
    ("kind", "limit"),
    [
        ("PHOTO", 10 * _MIB),
        ("VOICE", 50 * _MIB),
        ("DOCUMENT", 50 * _MIB),
        ("VIDEO", 50 * _MIB),
        ("ANIMATION", 50 * _MIB),
    ],
)
def test_telegram_media_limits_include_boundary_and_surface_all_numbers(
    modules: tuple[Any, Any, Any], kind: str, limit: int
) -> None:
    platform, outbound, media = modules
    target = platform.ChatIdentity(
        platform.Platform.TELEGRAM, platform.IdentityKind.USER, "44"
    )
    item = getattr(media, kind)
    assert (
        outbound.OutboundMediaPlan(
            target, (outbound.OutboundMediaItem(item, "测试附件", limit),)
        ).target
        == target
    )
    file_name = r"C:\private\样例.jpg"
    with pytest.raises(outbound.MediaSizeLimitError) as failure:
        outbound.OutboundMediaPlan(
            target,
            (outbound.OutboundMediaItem(item, file_name, limit + 1),),
        )
    error = failure.value
    assert error.direction == "upload"
    assert error.file_name == "样例.jpg"
    assert "private" not in str(error)
    assert str(limit + 1) in str(error)
    assert str(limit) in str(error)


def test_download_boundary_unknown_size_and_untrusted_url(
    modules: tuple[Any, Any, Any],
) -> None:
    platform, outbound, _ = modules
    target = platform.Platform.TELEGRAM
    outbound.check_media_download(target, file_name="a.zip", size_bytes=_DL_LIMIT)
    with pytest.raises(ValueError, match="已核实"):
        outbound.check_media_download(target, file_name="a.zip", size_bytes=None)
    with pytest.raises(outbound.MediaSizeLimitError) as failure:
        outbound.check_media_download(
            target,
            file_name="https://private.invalid/token?secret=1",
            size_bytes=_DL_LIMIT + 1,
        )
    error = failure.value
    assert error.direction == "download"
    assert error.size_bytes == _DL_LIMIT + 1
    assert error.limit_bytes == _DL_LIMIT
    assert "未命名附件" in str(error)
    assert "secret" not in str(error)


def test_telegram_native_album_shape_and_item_sizes(
    modules: tuple[Any, Any, Any],
) -> None:
    platform, outbound, media = modules
    target = platform.ChatIdentity(
        platform.Platform.TELEGRAM, platform.IdentityKind.GROUP, "-45"
    )
    photo = outbound.OutboundMediaItem(media.PHOTO, "a.jpg", 0)
    video = outbound.OutboundMediaItem(media.VIDEO, "a.mp4", 0)
    audio = outbound.OutboundMediaItem(media.VOICE, "a.ogg", 0)
    doc = outbound.OutboundMediaItem(media.DOCUMENT, "a.pdf", 0)
    assert outbound.OutboundMediaPlan(target, (photo, video)).items == (photo, video)
    assert outbound.OutboundMediaPlan(target, (photo,) * 10).items[-1] == photo
    assert outbound.OutboundMediaPlan(target, (doc, doc)).items == (doc, doc)
    for items in ((photo,) * 11, (photo, doc), (audio, audio)):
        with pytest.raises(ValueError, match="相册"):
            outbound.OutboundMediaPlan(target, items)
    with pytest.raises(outbound.MediaSizeLimitError):
        large = outbound.OutboundMediaItem(media.PHOTO, "大.jpg", 11 * _MIB)
        outbound.OutboundMediaPlan(target, (photo, large))


def test_existing_qq_path_not_subject_to_telegram_sizes(
    modules: tuple[Any, Any, Any],
) -> None:
    platform, outbound, media = modules
    target = platform.qq_user(44)
    item = outbound.OutboundMediaItem(media.PHOTO, "large.jpg", 100 * _MIB)
    assert outbound.OutboundMediaPlan(target, (item,)).items == (item,)
    outbound.check_media_download(
        target.platform, file_name=item.file_name, size_bytes=item.size_bytes
    )
