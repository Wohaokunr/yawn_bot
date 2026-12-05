"""Offline validation of the small response envelope accepted for rate limiting."""

import importlib
import json
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

import pytest
from test_platform_identity import platform

__all__ = ["platform"]

Parser = Callable[[int, bytes | str | None], int | None]


@pytest.fixture(scope="module")
def parse_delay(platform: Any) -> Parser:
    return importlib.import_module(
        f"{platform.__name__}.telegram_retry_after"
    ).parse_telegram_retry_after


def envelope(delay: object = 1, **fields: object) -> str:
    body = {"ok": False, "error_code": 429, "parameters": {"retry_after": delay}}
    return json.dumps({**body, **fields}, ensure_ascii=False)


@pytest.mark.parametrize("delay", [1, 60, (1 << 31) - 1])
def test_valid_delay(parse_delay: Parser, delay: int) -> None:
    content = envelope(delay, description="稍后再试")
    assert parse_delay(HTTPStatus.TOO_MANY_REQUESTS, content) == delay
    assert parse_delay(429, content.encode()) == delay


@pytest.mark.parametrize("status", [200, 400, 503, True, 429.0, "429"])
def test_requires_actual_http_429(parse_delay: Parser, status: Any) -> None:
    assert parse_delay(status, envelope()) is None


@pytest.mark.parametrize("delay", [None, True, False, 0, -1, "1", 1.0, 1 << 31, [], {}])
def test_invalid_delay(parse_delay: Parser, delay: object) -> None:
    assert parse_delay(429, envelope(delay)) is None


@pytest.mark.parametrize(
    "body",
    [
        None,
        b"",
        b"\xff",
        b"{",
        "[]",
        "null",
        "{}",
        "private response body",
        envelope(ok=0),
        envelope(ok=True),
        envelope(error_code="429"),
        envelope(error_code=429.0),
        envelope(error_code=400),
        envelope(parameters=[]),
        envelope(parameters={}),
        envelope().replace('"ok": false, ', ""),
        envelope().replace('"retry_after": 1', '"retry_after": 2, "retry_after": 1'),
        envelope()[:-1] + ', "unknown": NaN}',
        envelope(description="x" * 4096).encode(),
        envelope(description="猫" * 1500),
        envelope(description="\ud800"),
        envelope()[:-1] + ', "unknown": ' + "[" * 15 + "]" * 15 + "}",
        "[" * 1700 + "]" * 1700,
    ],
    ids=[
        "absent",
        "empty",
        "invalid-utf8",
        "truncated",
        "array",
        "null",
        "empty-object",
        "raw-text",
        "falsy-ok",
        "success",
        "string-code",
        "float-code",
        "wrong-code",
        "params-array",
        "no-delay",
        "no-ok",
        "ambiguous-delay",
        "non-json-number",
        "oversized-bytes",
        "oversized-utf8",
        "unpaired-surrogate",
        "deep-field",
        "decoder-recursion",
    ],
)
def test_invalid_body(parse_delay: Parser, body: bytes | str | None) -> None:
    assert parse_delay(429, body) is None
