"""Run Markdown sends through the real Telegram adapter with stubbed HTTP."""

from __future__ import annotations

import json
import re
from html import unescape
from typing import TYPE_CHECKING, Any

import pytest
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram.exception import NetworkError
from nonebot.drivers import Response
from test_telegram_text_pacer_integration import _bot, platform, runtime

if TYPE_CHECKING:
    from nonebot.drivers import Request
    from test_telegram_text_pacer_integration import _Clock

    from src.plugins.yawn_core.platform.message import OutboundText
    from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound
    from src.yawn_telegram_adapter import Adapter

__all__ = ["platform", "runtime"]

_LIMIT = 4096
_CHAT = 42


@pytest.fixture
def wire(
    runtime: tuple[Adapter, _Clock], monkeypatch: pytest.MonkeyPatch
) -> tuple[TelegramTextOutbound, list[dict[str, Any]]]:
    from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound

    adapter, clock = runtime
    seen: list[dict[str, Any]] = []

    async def request(_adapter: TelegramAdapter, setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        assert isinstance(setup.json, dict)
        assert setup.json["chat_id"] == str(_CHAT)
        assert json.loads(setup.json["link_preview_options"]) == {"is_disabled": True}
        seen.append({**setup.json, "time": clock.now})
        message = {
            "message_id": len(seen),
            "date": 1,
            "chat": {"id": _CHAT, "type": "private"},
        }
        return Response(200, content=json.dumps({"ok": True, "result": message}))

    monkeypatch.setattr(TelegramAdapter, "request", request)
    return TelegramTextOutbound(_bot(adapter, "12")), seen


def _reply(
    text: str, *, platform_name: str = "telegram", ident: int = _CHAT
) -> OutboundText:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.platform.message import OutboundText

    kind = IdentityKind.USER if ident > 0 else IdentityKind.GROUP
    return OutboundText(ChatIdentity(Platform(platform_name), kind, str(ident)), text)


@pytest.mark.asyncio
async def test_html_mode_uses_escaped_blocks_without_affecting_plain_send(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]],
) -> None:
    sender, seen = wire
    source = "# 标题 <b>literal</b>\n> quote & text"
    assert await sender.send_private_markdown(_reply(source)) == ("1",)
    assert seen[0]["text"] == (
        "<b>标题 &lt;b&gt;literal&lt;/b&gt;</b>\n"
        "<blockquote>quote &amp; text</blockquote>"
    )
    assert seen[0]["parse_mode"] == "HTML"
    assert await sender.send_text(_reply(source)) == "2"
    assert seen[1]["text"] == source and "parse_mode" not in seen[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parts",
    [
        ("```python\n不闭合 <code>",),
        ("x" * _LIMIT, "🦊&"),
    ],
    ids=["incomplete-fence", "over-limit"],
)
async def test_local_format_fallback_uses_exact_paced_plain_chunks(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]], parts: tuple[str, ...]
) -> None:
    sender, seen = wire
    actual = await sender.send_private_markdown(_reply("".join(parts)))
    assert actual == tuple(str(i) for i in range(1, len(parts) + 1))
    assert [p["text"] for p in seen] == list(parts)
    assert all("parse_mode" not in p for p in seen)
    assert [p["time"] for p in seen] == [seen[0]["time"] + i for i in range(len(parts))]


@pytest.mark.asyncio
async def test_wrong_target_never_reaches_http(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]],
) -> None:
    sender, seen = wire
    for out in (_reply("text", platform_name="qq"), _reply("text", ident=-_CHAT)):
        with pytest.raises(ValueError):
            await sender.send_private_markdown(out)
    assert not seen


@pytest.mark.asyncio
async def test_unknown_html_delivery_does_not_trigger_plain_retry(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sender, _ = wire
    attempts: list[Request] = []

    async def fail(_adapter: TelegramAdapter, request: Request) -> Response:
        attempts.append(request)
        raise TimeoutError

    monkeypatch.setattr(TelegramAdapter, "request", fail)
    with pytest.raises(NetworkError):
        await sender.send_private_markdown(_reply("# 私聊标题"))
    (attempt,) = attempts
    assert attempt.json is not None and attempt.json["parse_mode"] == "HTML"


def _long_reply() -> tuple[str, tuple[str, ...]]:
    first = "🦊" * 1800
    code = "<payload>\nreturn result"
    last = "尾" * 3500 + " [reference](https://example.com/?a=1&b=2)"
    source = f"# {first}\n```python\n{code}\n```\n{last}"
    expected = (
        f"<b>{first}</b>\n<pre>&lt;payload&gt;\nreturn result</pre>\n",
        "尾" * 3500 + ' <a href="https://example.com/?a=1&amp;b=2">reference</a>',
    )
    return source, expected


@pytest.mark.asyncio
async def test_long_markdown_keeps_blocks_and_links_intact_and_paced(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]],
) -> None:
    sender, seen = wire
    source, expected = _long_reply()
    assert await sender.send_private_markdown(_reply(source)) == ("1", "2")
    assert tuple(item["text"] for item in seen) == expected
    assert all(item["parse_mode"] == "HTML" for item in seen)
    assert all(len(item["text"].encode("utf-16-le")) // 2 <= _LIMIT for item in seen)
    assert seen[1]["time"] == seen[0]["time"] + 1


@pytest.mark.asyncio
async def test_late_unclosed_fence_selects_plain_before_the_first_send(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]],
) -> None:
    sender, seen = wire
    source, _ = _long_reply()
    source += "\n```python\nnot closed"
    assert len(await sender.send_private_markdown(_reply(source))) > 1
    assert "".join(item["text"] for item in seen) == source
    assert all("parse_mode" not in item for item in seen)


@pytest.mark.asyncio
async def test_second_html_send_uncertain_never_replays_first_chunk(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sender, seen = wire
    original = TelegramAdapter.request
    attempted: list[str] = []

    async def second_times_out(adapter: TelegramAdapter, request: Request) -> Response:
        assert request.json and request.json["parse_mode"] == "HTML"
        attempted.append(request.json["text"])
        if len(attempted) > 1:
            raise TimeoutError
        return await original(adapter, request)

    monkeypatch.setattr(TelegramAdapter, "request", second_times_out)
    source, expected = _long_reply()
    with pytest.raises(NetworkError):
        await sender.send_private_markdown(_reply(source + "\n" + "x" * 3500))
    assert tuple(attempted) == (*expected[:-1], expected[-1] + "\n")
    assert len(seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fence", ["```", "~~~~"])
async def test_shared_private_delivery_preserves_real_telegram_long_markdown(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]], fence: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.private_delivery import (
        TextDeliveryReceipt,
        deliver,
    )

    sender, seen = wire
    code = "\n".join(
        f'print("<&🦊> ||| 【节奏:分条】 [图片:sandbox:literal.png]")  # {line:04d}'
        for line in range(130)
    )
    source = (
        "# [参考](https://example.com/?a=1&b=2)\n\n"
        "> HTML <b>literal</b> & content\n"
        f"{fence}py\n{code}\n{fence}"
    )
    planned: list[str] = []

    async def authorized() -> bool:
        return True

    async def send_text(text: str) -> TextDeliveryReceipt:
        planned.append(text)
        ids = await sender.send_private_markdown(
            _reply(text), before_attempt=authorized
        )
        return TextDeliveryReceipt((text,) if ids else (), complete=bool(ids))

    result = await deliver(-12, f"【节奏:分条】{source}", send_text=send_text)
    assert planned == result.delivered == [source]
    assert result.planned == 1 and not result.delivery_unknown
    assert len(seen) > 1 and all(item["parse_mode"] == "HTML" for item in seen)
    wire_text = "".join(item["text"] for item in seen)
    assert '<b><a href="https://example.com/?a=1&amp;b=2">参考</a></b>' in wire_text
    assert (
        "<blockquote>HTML &lt;b&gt;literal&lt;/b&gt; &amp; content</blockquote>"
        in wire_text
    )
    pre_blocks = re.findall(r"<pre>(.*?)</pre>", wire_text, re.DOTALL)
    assert "".join(map(unescape, pre_blocks)) == code


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["revoked", "unknown"])
async def test_shared_private_delivery_stops_during_a_native_markdown_part(
    wire: tuple[TelegramTextOutbound, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
    stop: str,
) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
    )
    from src.plugins.yawn_core.yawn_agent.private_delivery import (
        TextDeliveryReceipt,
        deliver,
    )

    sender, seen = wire
    source, expected = _long_reply()
    original = TelegramAdapter.request
    attempted: list[str] = []
    revoked = False

    async def request(adapter: TelegramAdapter, setup: Request) -> Response:
        assert setup.json and setup.json["parse_mode"] == "HTML"
        attempted.append(setup.json["text"])
        if stop == "unknown" and len(attempted) > 1:
            raise TimeoutError
        return await original(adapter, setup)

    async def authorized() -> bool:
        return stop != "revoked" or not seen

    async def send_text(text: str) -> TextDeliveryReceipt:
        nonlocal revoked
        try:
            ids = await sender.send_private_markdown(
                _reply(text), before_attempt=authorized
            )
        except TelegramOutboundAuthorizationError:
            revoked = True
            return TextDeliveryReceipt()
        return TextDeliveryReceipt((text,) if ids else (), complete=bool(ids))

    monkeypatch.setattr(TelegramAdapter, "request", request)
    result = await deliver(-12, source, send_text=send_text)
    assert attempted == list(expected[:1] if stop == "revoked" else expected)
    assert revoked is (stop == "revoked")
    assert result.delivery_unknown is (stop == "unknown")
    assert len(seen) == 1 and result.delivered == [] and result.planned == 1
