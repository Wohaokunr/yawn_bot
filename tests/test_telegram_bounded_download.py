"""Telegram 下载必须预检已知大小，并在实际读取超限时立即关闭流。"""

from __future__ import annotations

import asyncio
import importlib
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest
from test_platform_identity import platform

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from types import ModuleType

__all__ = ["platform"]

_LIMIT = 20 * 1024 * 1024


@pytest.fixture(scope="module")
def download(platform: Any) -> ModuleType:
    return importlib.import_module(f"{platform.__name__}.telegram_download")


class Source:
    def __init__(self, *parts: object) -> None:
        self.parts = parts
        self.opened = self.closed = self.pulled = 0

    @asynccontextmanager
    async def open(self) -> AsyncIterator[AsyncIterator[Any]]:
        self.opened += 1

        async def chunks() -> AsyncIterator[Any]:
            for part in self.parts:
                self.pulled += 1
                if isinstance(part, BaseException):
                    raise part
                yield part

        try:
            yield chunks()
        finally:
            self.closed += 1


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [_LIMIT + 1, -1, True, "1"])
async def test_preflight_before_open(download: ModuleType, size: object) -> None:
    source = Source(b"x")
    with pytest.raises(ValueError):
        await download.collect_telegram_download(source.open, size_bytes=size)
    assert source.opened == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [None, 0])
async def test_empty(download: ModuleType, size: int | None) -> None:
    source = Source(b"")
    assert await download.collect_telegram_download(source.open, size_bytes=size) == b""
    assert source.opened == source.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [None, _LIMIT])
async def test_exact_limit_in_chunks(download: ModuleType, size: int | None) -> None:
    block = b"x" * (_LIMIT // 2)
    source = Source(block, b"", block)
    data = await download.collect_telegram_download(source.open, size_bytes=size)
    assert isinstance(data, bytes)
    assert len(data) == _LIMIT
    assert source.opened == source.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [None, _LIMIT])
async def test_actual_limit_before_more_reads(
    download: ModuleType, size: int | None
) -> None:
    source = Source(b"x" * _LIMIT, b"!", AssertionError)
    with pytest.raises(ValueError) as error:
        await download.collect_telegram_download(
            source.open, size_bytes=size, file_name="/private/directory/photo.png"
        )
    exc: Any = error.value
    assert (exc.direction, exc.file_name, exc.limit_bytes, exc.size_bytes) == (
        "download",
        "photo.png",
        _LIMIT,
        _LIMIT + 1,
    )
    assert "private" not in str(exc)
    assert (source.opened, source.pulled, source.closed) == (1, 2, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("parts", "expected_reads"), [([b"x"], 1), ([b"xxx", b"later"], 1)]
)
async def test_inconsistent_size_never_returns_prefix(
    download: ModuleType,
    parts: list[bytes],
    expected_reads: int,
) -> None:
    source = Source(*parts)
    with pytest.raises(ValueError, match="长度"):
        await download.collect_telegram_download(source.open, size_bytes=2)
    assert source.pulled == expected_reads
    assert source.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (bytearray(b"x"), TypeError),
        (OSError(), OSError),
        (asyncio.CancelledError(), asyncio.CancelledError),
    ],
)
async def test_failure_releases_stream(
    download: ModuleType,
    fault: object,
    error: type[BaseException],
) -> None:
    source = Source(b"abc", fault, b"later")
    with pytest.raises(error):
        await download.collect_telegram_download(source.open)
    assert (source.opened, source.pulled, source.closed) == (1, 2, 1)


@pytest.mark.asyncio
async def test_transport_cannot_suppress_error_into_success(
    download: ModuleType,
) -> None:
    source = Source(b"prefix", OSError())

    @asynccontextmanager
    async def suppressing() -> AsyncIterator[AsyncIterator[Any]]:
        try:
            async with source.open() as chunks:
                yield chunks
        except OSError:
            pass

    with pytest.raises(ValueError, match="未完整"):
        await download.collect_telegram_download(suppressing)
    assert source.closed == 1


@pytest.mark.asyncio
async def test_preserves_binary_order(download: ModuleType) -> None:
    source = Source(b"\xff", b"", b"\x00\x01")
    assert (
        await download.collect_telegram_download(source.open, size_bytes=3)
        == b"\xff\x00\x01"
    )
    assert source.closed == 1


@pytest.mark.asyncio
async def test_cancelling_waiting_reader_exits_context(download: ModuleType) -> None:
    waiting = asyncio.Event()
    closed = asyncio.Event()

    async def chunks() -> AsyncIterator[bytes]:
        yield b"partial"
        waiting.set()
        await asyncio.Event().wait()
        pytest.fail("a cancelled reader cannot advance again")

    @asynccontextmanager
    async def source() -> AsyncIterator[AsyncIterator[bytes]]:
        try:
            yield chunks()
        finally:
            closed.set()

    task = asyncio.create_task(download.collect_telegram_download(source))
    await asyncio.wait_for(waiting.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()
