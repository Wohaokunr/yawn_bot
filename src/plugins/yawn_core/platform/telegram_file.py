"""Opt-in bounded file retrieval through the official Telegram Bot API."""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx
from nonebot.adapters.telegram import Adapter, Bot

from .identity import Platform
from .outbound import MediaSizeLimitError, check_media_download
from .telegram_download import collect_telegram_download

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


_API_ORIGIN = "https://api.telegram.org"
_FILE_ID = re.compile(r"[A-Za-z0-9_-]{1,512}")
_TOKEN = re.compile(r"[1-9][0-9]*:[A-Za-z0-9_-]+")
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
_MAX_PATH = 512
_MAX_LENGTH_DIGITS = 16
_CHUNK_SIZE = 64 * 1024
_TOTAL_SECONDS = 60.0
_IO_SECONDS = 15.0


class TelegramFileDownloadError(ValueError):
    """A safe error that does not expose Telegram's token or storage path."""


def _file_path(path: str | None) -> str:
    if (
        not path
        or len(path) > _MAX_PATH
        or any(not _PATH_SEGMENT.fullmatch(part) for part in path.split("/"))
    ):
        msg = "Telegram 未返回可下载的文件路径"
        raise TelegramFileDownloadError(msg)
    return path


def _checked_size(
    value: int | None, file_name: str | None, expected: int | None
) -> int | None:
    if value is None:
        return expected
    check_media_download(Platform.TELEGRAM, file_name=file_name, size_bytes=value)
    if expected is not None and expected != value:
        msg = "Telegram 附件的大小声明不一致"
        raise TelegramFileDownloadError(msg)
    return value


class TelegramFileDownload:
    """Retrieve an attachment ID already authorized by the caller, never a URL."""

    def __init__(self, bot: Bot) -> None:
        if not isinstance(bot, Bot) or not isinstance(bot.adapter, Adapter):
            msg = "附件下载需要绑定 Telegram Bot"
            raise TypeError(msg)
        self._bot = bot
        self._proxy = bot.adapter.adapter_config.proxy
        self._official_token()

    def _official_token(self) -> str:
        config = self._bot.bot_config
        if config.api_server != f"{_API_ORIGIN}/":
            msg = "附件下载仅支持官方 Telegram Bot API"
            raise TelegramFileDownloadError(msg)
        if not _TOKEN.fullmatch(config.token):
            msg = "Telegram Bot 配置无效"
            raise TelegramFileDownloadError(msg)
        return config.token

    async def download(
        self,
        file_id: str,
        *,
        file_name: str | None = None,
        size_bytes: int | None = None,
    ) -> bytes:
        if not isinstance(file_id, str) or not _FILE_ID.fullmatch(file_id):
            msg = "需要有效的 Telegram 附件文件 ID"
            raise TelegramFileDownloadError(msg)
        expected = _checked_size(size_bytes, file_name, None)
        try:
            return await asyncio.wait_for(
                self._download(file_id, file_name, expected), timeout=_TOTAL_SECONDS
            )
        except (MediaSizeLimitError, TelegramFileDownloadError):
            raise
        except Exception:  # noqa: BLE001 - redact all SDK and transport failures
            # Neither SDK messages nor HTTPX exceptions can escape with URLs,
            # credentials or upstream descriptions. Cancellation still propagates.
            pass
        msg = "Telegram 附件下载未完成"
        raise TelegramFileDownloadError(msg) from None

    async def _download(
        self, file_id: str, file_name: str | None, expected: int | None
    ) -> bytes:
        token = self._official_token()
        file = await self._bot.get_file(file_id=file_id)
        expected = _checked_size(file.file_size, file_name, expected)
        path = _file_path(file.file_path)
        url = f"{_API_ORIGIN}/file/bot{token}/{path}"
        async with (
            httpx.AsyncClient(
                proxy=self._proxy,
                trust_env=False,
                follow_redirects=False,
                timeout=_IO_SECONDS,
                headers={"Accept-Encoding": "identity"},
            ) as client,
            client.stream("GET", url) as response,
        ):
            if (
                response.status_code != HTTPStatus.OK
                or response.headers.get("content-encoding", "identity").lower()
                != "identity"
            ):
                msg = "Telegram 未返回可用的附件内容"
                raise TelegramFileDownloadError(msg)
            length = response.headers.get("content-length")
            if length is not None:
                if (
                    not 1 <= len(length) <= _MAX_LENGTH_DIGITS
                    or not length.isascii()
                    or not length.isdecimal()
                ):
                    msg = "Telegram 返回了无效的附件大小"
                    raise TelegramFileDownloadError(msg)
                expected = _checked_size(int(length), file_name, expected)

            @asynccontextmanager
            async def chunks() -> AsyncIterator[AsyncIterator[bytes]]:
                yield response.aiter_raw(chunk_size=_CHUNK_SIZE)

            return await collect_telegram_download(
                chunks, file_name=file_name, size_bytes=expected
            )
