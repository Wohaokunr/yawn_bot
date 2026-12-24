"""Native Telegram artifact delivery using a synthetic runner and Bot API."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from nonebot.adapters.telegram.event import Event, PrivateMessageEvent
from test_telegram_media_upload import _message, _success, clock, platform, wire
from test_telegram_private_inbox_backend import _scope
from test_telegram_private_photo import _png
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["clock", "platform", "wire"]

_OUT = "out/report.txt"
_DOCUMENT = b"A local, ordinary result"
_LIMIT = 10 * 1024 * 1024


def _row(
    path: str = _OUT,
    size: int = len(_DOCUMENT),
    kind: str = "text",
    *,
    created: bool = True,
) -> dict[str, Any]:
    return {"path": path, "size": size, "kind": kind, "created": created}


def _receipt(*rows: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return {
        "workspace": "tc-64-64",
        "status": "ok",
        "exit_code": 0,
        "run_id": "4cde3429c78fb66d",
        "network": {"allowed": False, "enforced": True},
        "files": list(rows),
        **overrides,
    }


@pytest.fixture
def artifact_fixture(wire: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.artifacts import (
        telegram_private_artifact_sender,
    )
    from src.plugins.yawn_core.yawn_agent.private import delivery as private_delivery
    from src.plugins.yawn_core.yawn_agent.sandbox import client as sandbox_client

    outbound, calls, replies = wire
    event = Event.parse_event(_update("Send the results"))
    assert isinstance(event, PrivateMessageEvent)
    incoming = incoming_from_telegram(event)
    assert incoming is not None
    state = SimpleNamespace(
        incoming=incoming,
        bot=outbound._bot,
        calls=calls,
        replies=replies,
        runner=[],
        contents={_OUT: (_DOCUMENT, "text")},
        delivery=private_delivery,
    )

    def runner(request: httpx.Request) -> httpx.Response:
        state.runner.append(request)
        assert request.method == "GET"
        assert request.url.path == "/v1/workspaces/tc-64-64/file"
        payload, kind = state.contents[request.url.params["path"]]
        return httpx.Response(200, content=payload, headers={"X-File-Kind": kind})

    def client(_endpoint: Any, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="http://fake-runner.invalid",
            transport=httpx.MockTransport(runner),
            timeout=timeout,
        )

    monkeypatch.setenv("AGENT_SANDBOX_URL", "unix:///fake-runner.sock")
    monkeypatch.setattr(sandbox_client, "_client", client)

    def sender(
        run: dict[str, Any] | None,
        *,
        scope: Any = None,
        incoming: Any = None,
        allowed: Any = None,
    ) -> Any:
        return telegram_private_artifact_sender(
            state.bot,
            state.incoming if incoming is None else incoming,
            _scope() if scope is None else scope,
            run,
            before_attempt=AsyncMock(return_value=True) if allowed is None else allowed,
        )

    state.sender = sender
    state.text = AsyncMock(
        side_effect=lambda source: private_delivery.TextDeliveryReceipt(
            delivered=(source,), complete=True
        )
    )
    return state


@pytest.mark.asyncio
async def test_original_reply_planner_sends_native_photo_and_file_from_exact_receipt(
    artifact_fixture: SimpleNamespace,
) -> None:
    test = artifact_fixture
    png = _png()
    picture = "out/chart.png"
    test.contents[picture] = (png, "image")
    test.replies.extend(
        [_success(_message(42, TELEGRAM_ID)), _success(_message(43, TELEGRAM_ID))]
    )
    sender = test.sender(_receipt(_row(), _row(picture, len(png), "image")))

    result = await test.delivery.deliver(
        100,
        "说明：示例 `[文件:sandbox:out/example.txt]` 保留。\n\n"
        "[图片:sandbox:out/chart.png]\n[文件:sandbox:out/report.txt]",
        send_text=test.text,
        send_artifact=sender,
        sleep=AsyncMock(),
    )
    expected_status = (1, 1, 0, False)
    assert (
        result.images,
        result.files,
        result.dropped,
        result.delivery_unknown,
    ) == expected_status
    assert result.delivered == [
        "说明：示例 `[文件:sandbox:out/example.txt]` 保留。",
        "[图片]",
        "[文件: report.txt]",
    ]
    assert [r.url.path.rsplit("/", 1)[-1] for r in test.calls] == [
        "sendPhoto",
        "sendDocument",
    ]
    assert all(r.data["chat_id"] == str(TELEGRAM_ID) for r in test.calls)
    assert [r.files[0][1][1] for r in test.calls] == [png, _DOCUMENT]
    assert [r.url.params["path"] for r in test.runner] == [picture, _OUT]
    assert [int(r.url.params["max_bytes"]) for r in test.runner] == [
        len(png),
        len(_DOCUMENT),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "run",
    [
        None,
        _receipt(),  # neither stdout nor a model ref grants access
        _receipt(_row(), workspace="p100"),
        _receipt(_row(), workspace="tc-64-65"),
        _receipt(_row(), status="error"),
        _receipt(_row(), network={"allowed": True, "enforced": True}),
        _receipt(_row(created=False)),
        _receipt(_row("inbox/report.txt")),
        _receipt(_row("../report.txt")),
    ],
)
async def test_no_receipt_wrong_scope_or_input_file_never_becomes_a_read(
    artifact_fixture: SimpleNamespace,
    run: dict[str, Any] | None,
) -> None:
    test = artifact_fixture
    sender = test.sender(run)
    for path in (_OUT, "inbox/report.txt", "../report.txt"):
        receipt = await sender(test.delivery.OutItem("file", f"sandbox:{path}"))
        assert receipt.status == "not_sent"
    assert not test.runner and not test.calls


@pytest.mark.asyncio
async def test_oversize_is_reported_before_read_and_modified_length_never_uploads(
    artifact_fixture: SimpleNamespace,
) -> None:
    test = artifact_fixture
    ref = "sandbox:out/chart.png"
    sender = test.sender(_receipt(_row("out/chart.png", _LIMIT + 1, "image"), _row()))
    large = await sender(test.delivery.OutItem("image", ref))
    assert large.status == "not_sent" and large.notice is not None
    assert "chart.png" in large.notice and "上限 10 MiB" in large.notice
    assert "原文件还在" in large.notice and "作为文件原样发给我" in large.notice
    assert not test.runner and not test.calls
    test.contents[_OUT] = (b"changed", "text")
    stale = await sender(test.delivery.OutItem("file", f"sandbox:{_OUT}"))
    assert stale.status == "not_sent" and not test.calls
    assert len(test.runner) == 1


@pytest.mark.asyncio
async def test_large_document_suggests_split_without_reading_or_resending(
    artifact_fixture: SimpleNamespace,
) -> None:
    test = artifact_fixture
    document_size = 51 * 1024 * 1024
    sender = test.sender(_receipt(_row(size=document_size)))
    result = await test.delivery.deliver(
        100,
        f"[文件:sandbox:{_OUT}]",
        send_text=test.text,
        send_artifact=sender,
        sleep=AsyncMock(),
    )
    (notice,) = result.delivered
    assert "report.txt" in notice and "上限 50 MiB" in notice
    assert "20 MiB 分卷" in notice and "按 .part001、.part002" in notice
    assert "原文件还在" in notice and "不会自动压缩或重发" in notice
    assert not test.runner and not test.calls


@pytest.mark.asyncio
async def test_wrong_bot_wrong_platform_and_revoked_access_never_send(
    artifact_fixture: SimpleNamespace,
) -> None:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.platform.message import IncomingMessage

    test = artifact_fixture
    row = _receipt(_row())
    item = test.delivery.OutItem("file", f"sandbox:{_OUT}")
    qq = ChatIdentity(Platform.QQ, IdentityKind.USER, str(TELEGRAM_ID))
    for sender in (
        test.sender(row, scope=_scope(bot=13)),
        test.sender(row, incoming=IncomingMessage(qq, qq, "11", "QQ")),
        test.sender(row, allowed=AsyncMock(return_value=False)),
    ):
        assert (await sender(item)).status == "authorization_lost"
    assert not test.runner and not test.calls

    received = await test.delivery.deliver(
        100,
        "[文件:sandbox:out/report.txt] ||| 后面的文字",
        send_text=test.text,
        send_artifact=test.sender(row, allowed=AsyncMock(side_effect=[True, False])),
        sleep=AsyncMock(),
    )
    assert received.authorization_lost and not received.delivered
    assert len(test.runner) == 1 and not test.calls
    test.text.assert_not_awaited()


@pytest.mark.asyncio
async def test_known_missing_gets_notice_but_unknown_upload_does_not_retry(
    artifact_fixture: SimpleNamespace,
) -> None:
    test = artifact_fixture
    text = "[文件:sandbox:out/report.txt] ||| 不应在未知回执后发送"
    result = await test.delivery.deliver(
        100,
        text,
        send_text=test.text,
        send_artifact=test.sender(None),
        sleep=AsyncMock(),
    )
    assert result.dropped == 1 and "没有可核实" in result.delivered[0]
    assert not test.calls and not test.runner

    test.text.reset_mock()
    test.replies.append(_success(_message(42, TELEGRAM_ID + 1)))
    unknown = await test.delivery.deliver(
        100,
        text,
        send_text=test.text,
        send_artifact=test.sender(_receipt(_row())),
        sleep=AsyncMock(),
    )
    assert unknown.delivery_unknown and not unknown.delivered
    assert len(test.calls) == len(test.runner) == 1
    test.text.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmed_artifact_cannot_be_sent_twice_by_duplicate_marker(
    artifact_fixture: SimpleNamespace,
) -> None:
    test = artifact_fixture
    test.replies.append(_success(_message(42, TELEGRAM_ID)))
    sender = test.sender(_receipt(_row()))
    item = test.delivery.OutItem("file", f"sandbox:{_OUT}")
    first = await sender(item)
    assert first.status == "confirmed" and first.message_id == "42"
    assert (await sender(item)).status == "not_sent"
    assert len(test.runner) == len(test.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_background_document_uses_native_receipt_without_sending_replaced_file(
    artifact_fixture: SimpleNamespace, *, changed: bool,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.artifacts import (
        capture_background_artifact,
        send_background_artifact,
    )

    test = artifact_fixture
    owner = _scope()
    path = "out/background-0123456789abcdef.xlsx"
    test.contents[path] = (_DOCUMENT, "other")
    allowed = AsyncMock(return_value=True)
    artifact = await capture_background_artifact(
        owner, f"sandbox:{path}", _receipt(_row(path, kind="other")), current=allowed,
    )
    assert artifact is not None
    if changed:
        test.contents[path] = (b"*" * len(_DOCUMENT), "other")
    test.replies.append(_success(_message(42, TELEGRAM_ID)))
    receipt = await send_background_artifact(
        test.bot, test.incoming, owner, artifact, before_attempt=allowed,
    )
    if changed:
        assert receipt.status == "not_sent"
        assert not test.calls
    else:
        assert receipt.status == "confirmed" and receipt.message_id == "42"
        assert len(test.calls) == 1
        filename, data, *_ = test.calls[0].files[0][1]
        assert filename.endswith(path.rsplit("/", 1)[1]) and data == _DOCUMENT
