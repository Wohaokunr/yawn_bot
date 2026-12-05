"""The real adapter must encode exactly the checked bytes; only HTTP is faked."""

from __future__ import annotations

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


@pytest.fixture
def wire(
    platform: Any,  # noqa: ARG001 - bootstrap NoneBot plugin
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TelegramMediaOutbound, list[Request], list[Response]]:
    from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound
    from src.yawn_telegram_adapter import Adapter

    adapter = object.__new__(Adapter)
    adapter.adapter_config = AdapterConfig()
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
            429, content=b'{"ok":false,"error_code":429,"parameters":{"retry_after":1}}'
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
