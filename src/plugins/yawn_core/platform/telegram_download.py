"""按实际读取的字节数限制 Telegram 附件下载，不解析路径或 URL。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .identity import Platform
from .outbound import check_media_download

if TYPE_CHECKING:
    from collections.abc import AsyncIterable, Callable
    from contextlib import AbstractAsyncContextManager


async def collect_telegram_download(
    open_stream: Callable[[], AbstractAsyncContextManager[AsyncIterable[bytes]]],
    *,
    file_name: str | None = None,
    size_bytes: int | None = None,
) -> bytes:
    """Collect one already authorized stream. The caller owns timeouts and chunk size.

    The factory must open lazily, release the transport on exit (including on
    cancellation), and yield bounded chunks rather than buffering the whole file.
    File metadata is for validation/display only, never used as an address.
    """
    if size_bytes is not None:
        check_media_download(
            Platform.TELEGRAM, file_name=file_name, size_bytes=size_bytes
        )
    data = bytearray()
    async with open_stream() as chunks:
        async for chunk in chunks:
            if type(chunk) is not bytes:
                msg = "Telegram 附件下载流必须提供字节块"
                raise TypeError(msg)
            count = len(data) + len(chunk)
            check_media_download(
                Platform.TELEGRAM, file_name=file_name, size_bytes=count
            )
            if size_bytes is not None and count > size_bytes:
                break
            data.extend(chunk)
        else:
            if size_bytes is None or len(data) == size_bytes:
                return bytes(data)

    # Also fail closed if an injected transport suppresses a stream error on exit.
    msg = "Telegram 附件下载未完整结束或长度与声明不符"
    raise ValueError(msg)
