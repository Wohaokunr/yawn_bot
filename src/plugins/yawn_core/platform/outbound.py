"""只读的媒体发送预检，以及原有 OneBot V11 纯文本发送。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from nonebot.adapters.onebot.v11 import MessageSegment

from .capabilities import MediaKind, platform_capabilities
from .identity import ChatIdentity, Platform
from .message import TextOutbound
from .qq import qq_outbound_call

if TYPE_CHECKING:
    from nonebot.adapters.onebot.v11 import Bot

    from .message import OutboundText


_MAX_DISPLAY_NAME = 120
_MIB = 1024 * 1024
_TELEGRAM_VISUAL_ALBUM = frozenset({MediaKind.PHOTO, MediaKind.VIDEO})


def _display_name(value: str | None) -> str:
    # Project only a safe leaf label; errors must not publish source paths.
    raw = value or ""
    if "://" in raw:
        return "未命名附件"
    leaf = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in leaf if c.isprintable()).strip()[:_MAX_DISPLAY_NAME]
    return name if name and name not in {".", ".."} else "未命名附件"


def _validate_size(size_bytes: int) -> None:
    if type(size_bytes) is not int or size_bytes < 0:
        msg = "附件大小必须是已核实的非负字节数"
        raise ValueError(msg)


def _render_bytes(size: int) -> str:
    return f"{size / _MIB:g} MiB（{size} 字节）"


class MediaSizeLimitError(ValueError):
    """Transport-independent, user-readable rejection of an oversized file."""

    def __init__(
        self,
        *,
        file_name: str | None,
        size_bytes: int,
        limit_bytes: int,
        direction: Literal["upload", "download"],
    ) -> None:
        self.file_name = _display_name(file_name)
        self.size_bytes = size_bytes
        self.limit_bytes = limit_bytes
        self.direction = direction
        action = "上传" if direction == "upload" else "下载"
        super().__init__(
            f"无法{action}「{self.file_name}」：文件大小 {_render_bytes(size_bytes)}，"
            f"上限 {_render_bytes(limit_bytes)}。"
        )


@dataclass(frozen=True, slots=True)
class OutboundMediaItem:
    """A checked file descriptor, not a path, URL, stream, or send request."""

    kind: MediaKind
    file_name: str
    size_bytes: int

    def __post_init__(self) -> None:
        if not isinstance(self.kind, MediaKind):
            msg = "未声明这种出站附件类型"
            raise TypeError(msg)
        if not isinstance(self.file_name, str):
            msg = "附件文件名必须是字符串"
            raise TypeError(msg)
        _validate_size(self.size_bytes)
        object.__setattr__(self, "file_name", _display_name(self.file_name))


@dataclass(frozen=True, slots=True)
class OutboundMediaPlan:
    """Validate one attachment or a native album before any upload is attempted."""

    target: ChatIdentity
    items: tuple[OutboundMediaItem, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.target, ChatIdentity):
            msg = "附件目标必须为平台会话"
            raise TypeError(msg)
        if (
            not isinstance(self.items, tuple)
            or not self.items
            or any(not isinstance(item, OutboundMediaItem) for item in self.items)
        ):
            msg = "附件计划至少需要一个有效附件"
            raise ValueError(msg)
        capabilities = platform_capabilities(self.target.platform)
        if len(self.items) > 1:
            self._validate_album(capabilities.album_item_range)
        for item in self.items:
            limit = capabilities.max_upload_bytes(item.kind)
            if limit is not None and item.size_bytes > limit:
                raise MediaSizeLimitError(
                    file_name=item.file_name,
                    size_bytes=item.size_bytes,
                    limit_bytes=limit,
                    direction="upload",
                )

    def _validate_album(self, item_range: tuple[int, int] | None) -> None:
        if item_range is None:
            msg = "当前平台未声明原生相册发送"
            raise ValueError(msg)
        low, high = item_range
        if not low <= len(self.items) <= high:
            msg = f"相册应包含 {low} 到 {high} 个附件"
            raise ValueError(msg)
        kinds = {item.kind for item in self.items}
        if (
            self.target.platform is Platform.TELEGRAM
            and not kinds <= _TELEGRAM_VISUAL_ALBUM
            and kinds != {MediaKind.DOCUMENT}
        ):
            msg = "Telegram 相册可混发照片和视频，或只发文档"
            raise ValueError(msg)


def check_media_download(
    platform: Platform, *, file_name: str | None, size_bytes: int
) -> None:
    """Check a known size or the counted bytes; unknown sizes require a stream cap."""
    _validate_size(size_bytes)
    limit = platform_capabilities(platform).max_download_bytes
    if limit is not None and size_bytes > limit:
        raise MediaSizeLimitError(
            file_name=file_name,
            size_bytes=size_bytes,
            limit_bytes=limit,
            direction="download",
        )


class QQTextOutbound(TextOutbound):
    """使用指定的 QQ Bot 发送，不向默认 Bot 或其他平台回退。"""

    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_text(self, message: OutboundText) -> str:
        call = qq_outbound_call(message)
        response = await self._bot.call_api(
            call.api,
            **{
                call.id_field: call.target_id,
                "message": MessageSegment.text(call.text),
            },
        )
        message_id = response.get("message_id") if isinstance(response, dict) else None
        if type(message_id) is not int:
            msg = "OneBot 未返回有效的消息 ID"
            raise ValueError(msg)
        return str(message_id)
