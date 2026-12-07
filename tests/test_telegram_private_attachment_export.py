"""Exercise reply ownership, bounded getFile and the native, guarded send offline."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from nonebot.adapters.telegram.event import Event
from test_telegram_media_upload import _message, _success, clock, platform, wire
from test_telegram_private_transport import _update

__all__ = ["clock", "platform", "wire"]

_BODY = b"reference attachment"
_ID = "quoted-file_9"


def _reply(kind: str = "document") -> dict[str, Any]:
    update = _update("/发回附件")
    source = dict(_update()["message"], message_id=3)
    del source["text"]
    media = {"file_id": _ID, "file_unique_id": "unique", "file_size": len(_BODY)}
    if kind == "photo":
        source[kind] = [dict(media, width=2, height=2)]
    else:
        source[kind] = dict(media, file_name="original", width=2, height=2, duration=1)
        if kind == "animation":  # Telegram includes this backward-compatibility field.
            source["document"] = dict(media)
    update["message"]["reply_to_message"] = source
    return update


@pytest.fixture
def downloads(wire: Any, monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    outbound, _, _ = wire
    # Both the SDK and HTTPX transports are intercepted; no network is used.
    outbound._bot.bot_config.api_server = "https://api.telegram.org/"
    requests: list[httpx.Request] = []
    client_type = httpx.AsyncClient

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(_BODY))

    def client(**kwargs: Any) -> httpx.AsyncClient:
        return client_type(transport=httpx.MockTransport(reply), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return requests


def _file_result(**overrides: Any) -> dict[str, Any]:
    return {
        "file_id": _ID,
        "file_unique_id": "unique",
        "file_path": "media/file",
        **overrides,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["photo", "document", "animation", "video"])
async def test_self_reply_returns_once_through_the_same_bot(
    wire: Any, downloads: list[httpx.Request], kind: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_attachment_export import (
        export_telegram_private_attachment,
    )

    outbound, calls, replies = wire
    replies.extend((_success(_file_result()), _success(_message(44, 100))))
    guard = AsyncMock(return_value=True)
    result = await export_telegram_private_attachment(
        outbound._bot, Event.parse_event(_reply(kind)), before_attempt=guard
    )
    assert result == ("44",)
    metadata, sent = calls
    assert metadata.url.path.endswith("/getFile") and metadata.json == {"file_id": _ID}
    (download,) = downloads
    assert download.url.path.endswith("/media/file")
    assert sent.url.path.endswith("/send" + kind.capitalize())
    assert sent.data["chat_id"] == "100" and sent.files[0][1][1] == _BODY
    assert guard.await_count == 2  # noqa: PLR2004 - before download and at the wire


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("from", {"id": 101, "first_name": "other", "is_bot": False}),
        ("from", {"id": 100, "first_name": "bot", "is_bot": True}),
        ("chat", {"id": 101, "type": "private"}),
        ("chat", {"id": -21, "type": "supergroup"}),
        ("message_id", 0),
        ("message_id", 11),
        ("message_id", 12),
        ("has_protected_content", True),
        ("forward_date", 1),
        ("forward_origin", {"type": "hidden_user", "sender_user_name": "X", "date": 1}),
        ("via_bot", {"id": 42, "first_name": "inline", "is_bot": True}),
        ("business_connection_id", "another-connection"),
    ],
)
async def test_refuses_foreign_protected_and_forwarded_quotes_without_downloading(
    wire: Any, field: str, value: object
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_attachment_export import (
        TelegramAttachmentExportNotice,
        export_telegram_private_attachment,
    )

    outbound, calls, _ = wire
    update = _reply()
    update["message"]["reply_to_message"][field] = value
    with pytest.raises(TelegramAttachmentExportNotice, match="请回复"):
        await export_telegram_private_attachment(
            outbound._bot,
            Event.parse_event(update),
            before_attempt=AsyncMock(return_value=True),
        )
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["missing", "voice", "url", "path"])
async def test_only_opaque_ids_in_supported_reply_media(wire: Any, bad: str) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_attachment_export import (
        TelegramAttachmentExportNotice,
        export_telegram_private_attachment,
    )

    outbound, calls, _ = wire
    update = _reply("voice" if bad == "voice" else "document")
    message = update["message"]
    if bad == "missing":
        del message["reply_to_message"]
    elif bad in {"url", "path"}:
        message["reply_to_message"]["document"]["file_id"] = (
            "https://example.invalid" if bad == "url" else "/tmp/some-file"
        )
    with pytest.raises(TelegramAttachmentExportNotice, match="请回复"):
        await export_telegram_private_attachment(
            outbound._bot,
            Event.parse_event(update),
            before_attempt=AsyncMock(return_value=True),
        )
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("lose_before_download", [False, True])
async def test_revocation_at_download_or_paced_upload_sends_nothing(
    wire: Any, downloads: list[httpx.Request], *, lose_before_download: bool
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_attachment_export import (
        export_telegram_private_attachment,
    )

    outbound, calls, replies = wire
    replies.append(_success(_file_result()))
    guard = AsyncMock(side_effect=[False] if lose_before_download else [True, False])
    assert (
        await export_telegram_private_attachment(
            outbound._bot, Event.parse_event(_reply()), before_attempt=guard
        )
        is None
    )
    assert len(calls) == len(downloads) == int(not lose_before_download)
    assert all(request.url.path.endswith("/getFile") for request in calls)


@pytest.mark.asyncio
async def test_oversize_at_get_file_becomes_a_safe_private_notice(
    wire: Any, downloads: list[httpx.Request]
) -> None:
    from src.plugins.yawn_core.yawn_agent.telegram_private_attachment_export import (
        TelegramAttachmentExportNotice,
        export_telegram_private_attachment,
    )

    outbound, calls, replies = wire
    replies.append(_success(_file_result(file_size=21 * 1024 * 1024)))
    with pytest.raises(TelegramAttachmentExportNotice, match="20 MiB"):
        await export_telegram_private_attachment(
            outbound._bot,
            Event.parse_event(_reply()),
            before_attempt=AsyncMock(return_value=True),
        )
    assert len(calls) == 1 and not downloads
