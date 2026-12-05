"""平台媒体能力与大小上限：仅作能力筛选，不代表业务已实现或 Bot 已获授权。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .identity import Platform


class MediaKind(str, Enum):
    """单个出站附件的发送方式；图片按照片而不是文件发送。"""

    PHOTO = "photo"
    VOICE = "voice"
    DOCUMENT = "document"
    VIDEO = "video"
    ANIMATION = "animation"


@dataclass(frozen=True, slots=True)
class PlatformCapabilities:
    """None 表示本目录未声明固定上限，而不是协议保证不限量。"""

    media_kinds: frozenset[MediaKind]
    max_text_utf16_units: int | None
    max_download_bytes: int | None
    max_photo_upload_bytes: int | None
    max_other_upload_bytes: int | None
    # 原生相册的项数范围，含两端。None 表示未声明该能力。
    album_item_range: tuple[int, int] | None

    # Each set lists kinds that may be combined in a single native album.
    album_kind_sets: tuple[frozenset[MediaKind], ...] = ()

    def supports_media(self, kind: MediaKind) -> bool:
        """Report declared support, not implementation or permission."""
        return isinstance(kind, MediaKind) and kind in self.media_kinds

    def supports_album(self, kinds: tuple[MediaKind, ...]) -> bool:
        """Check one proposed native album against its count and composition."""
        if self.album_item_range is None:
            return False
        low, high = self.album_item_range
        if not low <= len(kinds) <= high or not all(map(self.supports_media, kinds)):
            return False
        return any(allowed.issuperset(kinds) for allowed in self.album_kind_sets)

    def max_upload_bytes(self, kind: MediaKind) -> int | None:
        """按发送方式查询（同一个文件按 document 发不等于按 photo 发）。"""
        if not self.supports_media(kind):
            msg = "未声明这种附件发送方式"
            raise ValueError(msg)
        if kind is MediaKind.PHOTO:
            return self.max_photo_upload_bytes
        return self.max_other_upload_bytes


_MIB = 1024 * 1024
# 显式列举，新增枚举成员时不会自动给所有平台声明能力。
_MEDIA = frozenset(
    {
        MediaKind.PHOTO,
        MediaKind.VOICE,
        MediaKind.DOCUMENT,
        MediaKind.VIDEO,
        MediaKind.ANIMATION,
    }
)
_QQ = PlatformCapabilities(
    media_kinds=_MEDIA,
    max_text_utf16_units=None,
    max_download_bytes=None,
    max_photo_upload_bytes=None,
    max_other_upload_bytes=None,
    album_item_range=None,
)
_TELEGRAM = PlatformCapabilities(
    media_kinds=_MEDIA,
    # 与本项目 Telegram 群文本回复/提醒现有的保守 UTF-16 长度约束一致。
    max_text_utf16_units=4096,
    max_download_bytes=20 * _MIB,
    max_photo_upload_bytes=10 * _MIB,
    max_other_upload_bytes=50 * _MIB,
    album_item_range=(2, 10),
    album_kind_sets=(
        frozenset({MediaKind.PHOTO, MediaKind.VIDEO}),
        frozenset({MediaKind.DOCUMENT}),
    ),
)


def platform_capabilities(platform: Platform) -> PlatformCapabilities:
    """读取平台声明；不向 QQ 降级，不探测网络，也不改动现有发送路径。"""
    if platform is Platform.QQ:
        return _QQ
    if platform is Platform.TELEGRAM:
        return _TELEGRAM
    msg = "未知平台，需要显式的 Platform"
    raise ValueError(msg)
