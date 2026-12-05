"""Drive the pinned getFile SDK and HTTPX through fully synthetic transports."""

# ruff: noqa: PLR2004

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import AdapterConfig, BotConfig
from nonebot.drivers import Response
from test_platform_identity import platform

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from types import SimpleNamespace

    from nonebot.drivers import Request

__all__ = ["platform"]

_TOKEN = "12:synthetic"
_FILE_ID = "example_file_1"
_LIMIT = 20 * 1024 * 1024


class _Body(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.parts = [b"bin", b"ary"]
        self.reads = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            self.reads += 1
            yield part

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def wire(platform: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:  # noqa: ARG001 - plugin setup
    from types import SimpleNamespace

    from src.plugins.yawn_core.platform import telegram_file
    from src.yawn_telegram_adapter import Adapter

    adapter = object.__new__(Adapter)
    adapter.adapter_config = AdapterConfig(proxy="http://proxy.invalid:8090")
    bot = Bot(adapter, "12", config=BotConfig(token=_TOKEN))
    state = SimpleNamespace(
        file={
            "file_id": _FILE_ID,
            "file_unique_id": "unique",
            "file_path": "photos/file_1.jpg",
        },
        body=_Body(),
        file_headers={},
        status=200,
        metadata_requests=[],
        data_requests=[],
        client_options=[],
        file_error=None,
        api_error=None,
        bot=bot,
        module=telegram_file,
    )

    async def metadata(_adapter: TelegramAdapter, request: Request) -> Response:
        state.metadata_requests.append(request)
        if state.api_error:
            raise state.api_error
        return Response(
            200, content=json.dumps({"ok": True, "result": state.file}).encode()
        )

    async def handle(request: httpx.Request) -> httpx.Response:
        state.data_requests.append(request)
        if state.file_error:
            raise state.file_error
        return httpx.Response(
            state.status, headers=state.file_headers, stream=state.body
        )

    client_type = httpx.AsyncClient

    def client(**options: Any) -> httpx.AsyncClient:
        state.client_options.append(options.copy())
        options.pop("proxy")  # Capture proxy settings without ever opening sockets.
        return client_type(transport=httpx.MockTransport(handle), **options)

    monkeypatch.setattr(TelegramAdapter, "request", metadata)
    monkeypatch.setattr(telegram_file.httpx, "AsyncClient", client)
    return state


@pytest.mark.asyncio
async def test_official_endpoints_bound_to_same_bot_and_proxy(
    wire: SimpleNamespace,
) -> None:
    result = await wire.module.TelegramFileDownload(wire.bot).download(_FILE_ID)
    assert result == b"binary"
    (get_file,) = wire.metadata_requests
    (download,) = wire.data_requests
    assert str(get_file.url) == f"https://api.telegram.org/bot{_TOKEN}/getFile"
    assert get_file.json == {"file_id": _FILE_ID}
    assert (
        str(download.url)
        == f"https://api.telegram.org/file/bot{_TOKEN}/photos/file_1.jpg"
    )
    assert download.headers["accept-encoding"] == "identity"
    assert wire.client_options[0]["proxy"] == "http://proxy.invalid:8090"
    assert wire.client_options[0]["trust_env"] is False
    assert wire.body.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["caller", "metadata", "header"])
async def test_known_oversize_rejected_before_reading_any_bytes(
    wire: SimpleNamespace, where: str
) -> None:
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError

    arguments = {}
    if where == "caller":
        arguments["size_bytes"] = _LIMIT + 1
    elif where == "metadata":
        wire.file["file_size"] = _LIMIT + 1
    else:
        wire.file_headers["content-length"] = str(_LIMIT + 1)
    with pytest.raises(MediaSizeLimitError) as exc:
        await wire.module.TelegramFileDownload(wire.bot).download(
            _FILE_ID, file_name="/private/example.jpg", **arguments
        )
    assert exc.value.file_name == "example.jpg"
    assert exc.value.size_bytes == _LIMIT + 1
    assert exc.value.limit_bytes == _LIMIT
    assert len(wire.metadata_requests) == int(where != "caller")
    assert len(wire.data_requests) == int(where == "header")
    assert wire.body.reads == 0


@pytest.mark.asyncio
async def test_unknown_size_cap_uses_stream_and_stops_early(
    wire: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.platform import capabilities
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError

    monkeypatch.setattr(
        capabilities, "_TELEGRAM", replace(capabilities._TELEGRAM, max_download_bytes=4)
    )
    monkeypatch.setattr(wire.module, "_CHUNK_SIZE", 3)
    wire.body.parts = [b"123", b"456", b"not read"]
    with pytest.raises(MediaSizeLimitError) as exc:
        await wire.module.TelegramFileDownload(wire.bot).download(_FILE_ID)
    assert exc.value.size_bytes == 6
    assert wire.body.reads == 2
    assert wire.body.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [None, "../file", "/local/file", "a/%2e%2e/b", "https://other.invalid/p", "a?b"],
)
async def test_unsafe_paths_never_reach_http(
    wire: SimpleNamespace, path: str | None
) -> None:
    wire.file["file_path"] = path
    with pytest.raises(wire.module.TelegramFileDownloadError, match="路径"):
        await wire.module.TelegramFileDownload(wire.bot).download(_FILE_ID)
    assert wire.data_requests == []


@pytest.mark.asyncio
async def test_redirect_never_sends_credentials_to_new_host(
    wire: SimpleNamespace,
) -> None:
    wire.status = 302
    wire.file_headers["location"] = "https://other.invalid/"
    with pytest.raises(wire.module.TelegramFileDownloadError):
        await wire.module.TelegramFileDownload(wire.bot).download(_FILE_ID)
    assert len(wire.data_requests) == 1
    assert wire.body.reads == 0
    assert wire.body.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["api", "file"])
async def test_external_error_does_not_leak_token_or_chain(
    wire: SimpleNamespace, where: str
) -> None:
    setattr(wire, f"{where}_error", RuntimeError(f"private: {_TOKEN}"))
    with pytest.raises(wire.module.TelegramFileDownloadError) as exc:
        await wire.module.TelegramFileDownload(wire.bot).download(_FILE_ID)
    assert _TOKEN not in str(exc.value)
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize("size,encoding", [("7", "identity"), ("6", "gzip")])
async def test_inconsistent_metadata_or_encoded_response_never_returns_content(
    wire: SimpleNamespace, size: str, encoding: str
) -> None:
    wire.file["file_size"] = 6
    wire.file_headers.update({"content-length": size, "content-encoding": encoding})
    with pytest.raises(wire.module.TelegramFileDownloadError):
        await wire.module.TelegramFileDownload(wire.bot).download(_FILE_ID)
    assert wire.body.reads == 0
    assert wire.body.closed


@pytest.mark.asyncio
async def test_url_input_or_custom_api_origin_is_not_allowed(
    wire: SimpleNamespace,
) -> None:
    with pytest.raises(wire.module.TelegramFileDownloadError):
        await wire.module.TelegramFileDownload(wire.bot).download(
            "https://other.invalid/"
        )
    downloader = wire.module.TelegramFileDownload(wire.bot)
    wire.bot.bot_config.api_server = "https://other.invalid/"
    with pytest.raises(wire.module.TelegramFileDownloadError):
        wire.module.TelegramFileDownload(wire.bot)
    with pytest.raises(wire.module.TelegramFileDownloadError):
        await downloader.download(_FILE_ID)
    assert wire.metadata_requests == []
    assert wire.data_requests == []


def test_download_url_is_removed_from_default_http_logs() -> None:
    import logging

    from src.yawn_log_guard import _SafeHTTPXRequest

    record = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        'HTTP Request: %s %s "%s %d %s"',
        (
            "GET",
            httpx.URL(f"https://api.telegram.org/file/bot{_TOKEN}/file"),
            "HTTP/1.1",
            200,
            "OK",
        ),
        None,
    )
    assert not _SafeHTTPXRequest().filter(record)
