"""Exercise the typed private document route without an API, model, or filesystem."""

from typing import Any

import pytest
from test_telegram_file_download import platform, wire
from test_telegram_private_file import _event

__all__ = ["platform", "wire"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "status", "expected"),
    [
        ("普通中文".encode(), "ok", "普通中文"),
        ("不是指令".encode("gb18030"), "ok", "不是指令"),
        (b"\x00binary", "unreadable", None),
        (b"   ", "unreadable", None),
        (b"a" * 4001, "ok", "a" * 4000 + "……（共 4001 字，只给了前 4000 字）"),
    ],
)
async def test_document_excerpt_from_sdk_and_bounded_stream(
    wire: Any, payload: bytes, status: str, expected: str | None
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.document import (
        read_telegram_private_document,
    )

    wire.body.parts = [payload]
    result = await read_telegram_private_document(
        wire.bot, _event("document", size=len(payload), file_name="REPORT.TXT")
    )
    assert result is not None
    assert (result.status, result.text) == (status, expected)
    assert len(wire.metadata_requests) == len(wire.data_requests) == 1
    assert "REPORT.TXT" not in repr(result)


@pytest.mark.asyncio
async def test_unsupported_or_oversized_document_does_not_request_file(
    wire: Any,
) -> None:
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        document as doc,
    )

    for file_name in ("slides.pptx", "archive.zip", "report.pdf", "no_suffix"):
        result = await doc.read_telegram_private_document(
            wire.bot, _event("document", file_name=file_name)
        )
        assert result is not None and result.status == "unsupported"
    result = await doc.read_telegram_private_document(
        wire.bot, _event("document", size=doc.MAX_SOURCE_BYTES + 1)
    )
    assert result is not None and result.status == "too_large_for_excerpt"
    limit = 20 * 1024 * 1024
    with pytest.raises(MediaSizeLimitError) as caught:
        await doc.read_telegram_private_document(
            wire.bot, _event("document", size=limit + 1)
        )
    assert caught.value.limit_bytes == limit
    for event in (
        _event("document", group=True),
        _event("document", album=True),
        _event("photo"),
    ):
        assert await doc.read_telegram_private_document(wire.bot, event) is None
    assert not wire.metadata_requests and not wire.data_requests
