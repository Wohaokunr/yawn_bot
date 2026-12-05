"""Extract only the permitted delay from a small Telegram Bot API 429 response."""

import json
from http import HTTPStatus

_MAX_BODY_BYTES = 4096
_MAX_DEPTH = 8
_MAX_DELAY = (1 << 31) - 1


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_non_json_number(_: str) -> object:
    raise ValueError


def _too_deep(value: object, depth: int = 1) -> bool:
    if isinstance(value, dict):
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return False
    return depth > _MAX_DEPTH or any(_too_deep(child, depth + 1) for child in children)


def parse_telegram_retry_after(
    status_code: int, content: bytes | str | None
) -> int | None:
    """Return a validated retry delay, or None without exposing any response data."""
    if not isinstance(status_code, int) or status_code != HTTPStatus.TOO_MANY_REQUESTS:
        return None
    if not isinstance(content, (bytes, str)) or len(content) > _MAX_BODY_BYTES:
        return None
    try:
        if isinstance(content, bytes):
            content = content.decode("utf-8")
        elif len(content.encode("utf-8")) > _MAX_BODY_BYTES:
            return None
        body = json.loads(
            content,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_non_json_number,
        )
    except (ValueError, RecursionError):
        return None
    return _delay_from_body(body)


def _delay_from_body(body: object) -> int | None:
    if not isinstance(body, dict) or body.get("ok") is not False or _too_deep(body):
        return None
    code = body.get("error_code")
    params = body.get("parameters")
    if (
        type(code) is not int
        or code != HTTPStatus.TOO_MANY_REQUESTS
        or not isinstance(params, dict)
    ):
        return None
    delay = params.get("retry_after")
    return delay if type(delay) is int and 1 <= delay <= _MAX_DELAY else None
