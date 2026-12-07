"""The real adapter must encode exactly the checked bytes; only HTTP is faked."""
# ruff: noqa: PLR2004

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import AdapterConfig, BotConfig
from nonebot.adapters.telegram.exception import NetworkError
from nonebot.drivers import Response
from test_platform_identity import platform

if TYPE_CHECKING:
    from nonebot.drivers import Request

    from src.plugins.yawn_core.platform.outbound import OutboundMediaPlan
    from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound

__all__ = ["platform"]

_RATE_LIMIT = b'{"ok":false,"error_code":429,"parameters":{"retry_after":7}}'


class _Clock:
    now = 100.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.now += delay


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def wire(
    platform: Any,  # noqa: ARG001 - bootstrap NoneBot plugin
    monkeypatch: pytest.MonkeyPatch,
    clock: _Clock,
) -> tuple[TelegramMediaOutbound, list[Request], list[Response]]:
    from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer
    from src.yawn_telegram_adapter import Adapter

    adapter = object.__new__(Adapter)
    adapter.adapter_config = AdapterConfig()
    adapter._outbound_pacers = {
        "12": TelegramOutboundPacer(clock=clock.monotonic, sleep=clock.sleep)
    }
    bot = Bot(
        adapter,
        "12",
        config=BotConfig(token="12:synthetic", api_server="https://offline.invalid/"),
    )
    calls: list[Request] = []
    replies: list[Response] = []

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        calls.append(setup)
        return replies.pop(0)

    monkeypatch.setattr(TelegramAdapter, "request", request)
    return TelegramMediaOutbound(bot), calls, replies


def _plan(
    items: list[tuple[str, str, int]],
    chat: str = "-42",
    kind: str = "group",
    platform_name: str = "telegram",
) -> OutboundMediaPlan:
    from src.plugins.yawn_core.platform.capabilities import MediaKind
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.platform.outbound import (
        OutboundMediaItem,
        OutboundMediaPlan,
    )

    return OutboundMediaPlan(
        ChatIdentity(Platform(platform_name), IdentityKind(kind), chat),
        tuple(OutboundMediaItem(MediaKind(k), name, size) for k, name, size in items),
    )


def _message(message_id: int, chat_id: int = -42) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "date": 1,
        "chat": {"id": chat_id, "type": "private" if chat_id > 0 else "group"},
    }


def _success(result: object) -> Response:
    return Response(200, content=json.dumps({"ok": True, "result": result}).encode())


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["photo", "voice", "document", "video", "animation"])
async def test_upload_uses_native_method_actual_bytes_and_only_the_bound_bot(
    wire: Any, kind: str
) -> None:
    outbound, calls, replies = wire
    body = b"\x00\xffnot a path"
    plan = _plan([(kind, '../n"a\nme.bin', len(body))], "42", "user")
    replies.append(_success(_message(9, 42)))
    assert await outbound.send_media(plan, (body,)) == ("9",)
    (request,) = calls
    field = "upload0_n_ame.bin"
    assert request.url.host == "offline.invalid"
    assert request.url.path == f"/bot12:synthetic/send{kind.capitalize()}"
    assert request.data == {"chat_id": "42", kind: f"attach://{field}"}
    assert request.files == [(field, (field, body, None))]
    assert request.json is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kinds", [("photo", "video"), ("document", "document")])
async def test_album_preserves_order_and_duplicate_names_without_overwriting_bytes(
    wire: Any, kinds: tuple[str, str]
) -> None:
    outbound, calls, replies = wire
    plan = _plan([(k, "同名.bin", 1) for k in kinds])
    replies.append(_success([_message(15), _message(16)]))
    assert await outbound.send_media(plan, (b"x", b"y")) == ("15", "16")
    (request,) = calls
    assert request.url.path.endswith("/sendMediaGroup")
    assert request.data["chat_id"] == "-42"
    media = json.loads(request.data["media"])
    names = ["upload0_同名.bin", "upload1_同名.bin"]
    assert media == [
        {"type": k, "media": f"attach://{n}"} for k, n in zip(kinds, names, strict=True)
    ]
    assert request.files == [
        (n, (n, b, None)) for n, b in zip(names, (b"x", b"y"), strict=True)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "kind", "platform_name"),
    [
        ("42", "user", "qq"),
        ("42", "group", "telegram"),
        ("-42", "user", "telegram"),
        ("@other", "user", "telegram"),
        ("0", "user", "telegram"),
        ("+42", "user", "telegram"),
        ("-01", "group", "telegram"),
        ("\uff14\uff12", "user", "telegram"),
        (str(2**52), "user", "telegram"),
    ],
)
async def test_reject_wrong_platform_or_noncanonical_id_before_http(
    wire: Any, target: str, kind: str, platform_name: str
) -> None:
    outbound, calls, _ = wire
    plan = _plan([("photo", "file", 1)], target, kind, platform_name)
    with pytest.raises(ValueError, match="Telegram"):
        await outbound.send_media(plan, (b"x",))
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "contents",
    [
        ("https://example.invalid/image",),
        ("/tmp/image",),
        (bytearray(b"x"),),
        (memoryview(b"x"),),
        [b"x"],
        (),
        (b"xx",),
        (b"",),
    ],
)
async def test_reject_missing_mutable_or_mismatched_content_before_http(
    wire: Any, contents: Any
) -> None:
    outbound, calls, _ = wire
    plan = _plan([("photo", "file", 1)])
    with pytest.raises((TypeError, ValueError)):
        await outbound.send_media(plan, contents)
    assert not calls


@pytest.mark.asyncio
async def test_oversized_second_album_attachment_measured_before_any_request(
    wire: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.platform import capabilities
    from src.plugins.yawn_core.platform.outbound import MediaSizeLimitError

    monkeypatch.setattr(
        capabilities,
        "_TELEGRAM",
        replace(capabilities._TELEGRAM, max_photo_upload_bytes=4),
    )

    outbound, calls, _ = wire
    plan = _plan([("video", "clip", 1), ("photo", "image", 1)])
    too_large = b"12345"
    with pytest.raises(MediaSizeLimitError) as info:
        await outbound.send_media(plan, (b"v", too_large))
    assert info.value.file_name == "image"
    assert info.value.size_bytes == len(too_large)
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        Response(
            429,
            content=b'{"ok":false,"error_code":429,"parameters":{"retry_after":"1"}}',
        ),
        _success([_message(1)]),
        _success([_message(1), _message(0)]),
        _success([_message(1), _message(2, -99)]),
    ],
)
async def test_unconfirmed_album_is_not_retried_or_split(
    wire: Any, response: Response
) -> None:
    outbound, calls, replies = wire
    replies.append(response)
    plan = _plan([("photo", "first", 1), ("photo", "second", 1)])
    with pytest.raises((NetworkError, ValueError)):
        await outbound.send_media(plan, (b"a", b"b"))
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kinds", [("photo",), ("photo", "video")])
async def test_media_retries_same_multipart_bytes_before_queued_text(
    wire: Any,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
    kinds: tuple[str, ...],
) -> None:
    outbound, _, _ = wire
    first_started, release_first = asyncio.Event(), asyncio.Event()
    calls: list[tuple[Request, float]] = []
    expected_ids = tuple(str(i + 10) for i in range(len(kinds)))
    messages = [_message(int(i)) for i in expected_ids]
    plan = _plan([(kind, "same.bin", 1) for kind in kinds])
    contents = tuple(bytes([i]) for i in range(len(kinds)))

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        calls.append((setup, clock.now))
        if len(calls) == 1:
            first_started.set()
            await release_first.wait()
            return Response(429, content=_RATE_LIMIT)
        if len(calls) == 2:
            return _success(messages[0] if len(kinds) == 1 else messages)
        return _success(_message(99))

    monkeypatch.setattr(TelegramAdapter, "request", request)
    sending = asyncio.create_task(outbound.send_media(plan, contents))
    await asyncio.wait_for(first_started.wait(), timeout=5)
    queued = asyncio.create_task(outbound._bot.send_message(chat_id=-42, text="after"))
    await asyncio.sleep(0)
    release_first.set()
    ids, text = await asyncio.gather(sending, queued)
    assert ids == expected_ids
    assert text.message_id == 99
    [(first, t0), (second, t1), (last, t2)] = calls
    assert (t0, t1, t2) == (100, 107, 108)
    assert first.data == second.data
    assert first.files and first.files == second.files
    assert last.url.path.endswith("/sendMessage")


@pytest.mark.asyncio
async def test_group_album_reserves_one_quota_slot_per_message(
    wire: Any, clock: _Clock
) -> None:
    outbound, calls, replies = wire
    bot = outbound._bot
    for _ in range(19):
        replies.append(_success(_message(9)))
        await bot.send_message(chat_id=-42, text="before album")
    assert clock.now == 118
    replies.append(_success([_message(10), _message(11)]))
    plan = _plan([("document", "one", 1), ("document", "two", 1)])
    assert await outbound.send_media(plan, (b"a", b"b")) == ("10", "11")
    assert clock.now == 160
    assert len(calls) == 20


@pytest.mark.asyncio
async def test_uncertain_media_timeout_does_not_replay(
    wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    outbound, calls, _ = wire

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        calls.append(setup)
        raise TimeoutError

    monkeypatch.setattr(TelegramAdapter, "request", request)
    with pytest.raises(NetworkError):
        await outbound.send_media(_plan([("photo", "file", 1)]), (b"x",))
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_confirmed_limit_is_never_retried_twice(wire: Any, clock: _Clock) -> None:
    outbound, calls, replies = wire
    replies.extend(Response(429, content=_RATE_LIMIT) for _ in range(2))
    with pytest.raises(NetworkError, match="rate-limited"):
        await outbound.send_media(_plan([("photo", "file", 1)]), (b"x",))
    assert len(calls) == 2
    assert clock.now == 107


@pytest.mark.asyncio
async def test_non_byte_path_does_not_replay_and_still_backs_off(
    wire: Any, clock: _Clock
) -> None:
    outbound, calls, replies = wire
    bot = outbound._bot
    replies.append(Response(429, content=_RATE_LIMIT))
    with pytest.raises(NetworkError, match="rate-limited"):
        await bot.send_photo(chat_id=-42, photo="opaque-synthetic-file-id")
    assert len(calls) == 1
    replies.append(_success(_message(10)))
    await bot.send_message(chat_id=-42, text="after")
    assert clock.now == 107


@pytest.mark.asyncio
async def test_private_media_rechecks_authorization_after_rate_limit(wire: Any) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
    )

    outbound, calls, replies = wire
    replies.append(Response(429, content=_RATE_LIMIT))
    allowed = iter((True, False))

    async def before_attempt() -> bool:
        return next(allowed)

    plan = _plan([("photo", "picture.png", 3)], "42", "user")
    with pytest.raises(TelegramOutboundAuthorizationError):
        await outbound.send_media(plan, (b"png",), before_attempt=before_attempt)
    assert len(calls) == 1
    assert "_yawn_private_media_authorization" not in calls[0].data
