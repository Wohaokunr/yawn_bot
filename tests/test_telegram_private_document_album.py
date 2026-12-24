"""Registered Telegram document albums with synthetic HTTP and local extraction."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram import Adapter as SDKAdapter
from nonebot.adapters.telegram.event import PrivateMessageEvent
from openai.types.chat import ChatCompletionMessage
from test_telegram_file_download import platform, wire
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

__all__ = ["chat", "pilot", "platform", "runtime", "wire"]

_MIB = 1024 * 1024


def _document(number: int, size: int, name: str = "report.txt") -> dict[str, Any]:
    update = _update(text=None)
    message = update["message"]
    message.pop("photo")
    message.update(
        message_id=number,
        media_group_id="local-document-album",
        caption=f"附件说明 {number}",
        document={
            "file_id": f"doc-{number}",
            "file_unique_id": f"unique-{number}",
            "file_size": size,
            "file_name": name,
        },
    )
    return update


@pytest.mark.asyncio
@pytest.mark.parametrize("deepseek_routed", (False, True))
async def test_registered_document_album_is_one_turn_after_shared_local_extraction(  # noqa: PLR0915
    pilot: Any,
    chat: Any,
    wire: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    deepseek_routed: bool,
) -> None:
    from src.plugins.yawn_core import deepseek
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, notices, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    send = type(bot.adapter).request
    docs = {"doc-30": "第一份真实文字".encode(), "doc-31": "第二份真实文字".encode()}

    async def request(adapter: Any, setup: Any) -> Any:
        if not setup.url.path.endswith("/getFile"):
            return await send(adapter, setup)
        file_id = setup.json["file_id"]
        payload = docs[file_id]
        wire.body.parts = [payload]
        wire.file.update(
            file_id=file_id,
            file_path=f"documents/{file_id}.txt",
            file_size=len(payload),
        )
        return await SDKAdapter.request(adapter, setup)

    monkeypatch.setattr(type(bot.adapter), "request", request)
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    complete = AsyncMock(
        return_value=ChatCompletionMessage(role="assistant", content="读到了两份文件。")
    )
    monkeypatch.setattr(deepseek.config, "deepseek_qq_documents", True)
    monkeypatch.setattr(deepseek.config, "deepseek_telegram_private", deepseek_routed)
    monkeypatch.setattr(deepseek.config, "deepseek_telegram_documents", False)
    monkeypatch.setattr(
        deepseek, "api_key", lambda: "synthetic-local-test" if deepseek_routed else None
    )
    deepseek_file_client = AsyncMock()
    monkeypatch.setattr(deepseek, "client", deepseek_file_client)
    enrollment = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": enrollment,
        "YAWN_TELEGRAM_PRIVATE_PILOT_MEDIA": "1",
    }
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot,
        environ=config,
        complete=complete,
    )
    assert matcher is not None

    async def post(number: int, *, single: bool = False, wave: int = 0) -> None:
        update = _document(number, len(docs[f"doc-{number}"]), f"{number}.txt")
        update["message"]["message_id"] += wave * 1000
        if single:
            del update["message"]["media_group_id"]
            update["message"]["message_id"] += 100
        elif config.get("YAWN_TELEGRAM_PRIVATE_PILOT_DOCUMENTS") == "1":
            update["message"]["media_group_id"] = f"opted-in-documents-{wave}"
            update["message"]["message_id"] += 200
        await bot.adapter._Adapter__handle_update(bot, update)

    try:
        await post(30, single=True)
        await asyncio.gather(post(31), post(30))
        assert not wire.metadata_requests and not wire.data_requests
        complete.assert_not_awaited()
        assert [n["text"] for n in notices] == ["Telegram 私聊文档读取未开启。"] * 2
        notices.clear()

        config["YAWN_TELEGRAM_PRIVATE_PILOT_DOCUMENTS"] = "1"
        monkeypatch.setattr(deepseek.config, "deepseek_qq_documents", False)
        if deepseek_routed:
            await post(30, single=True, wave=1)
            await asyncio.gather(post(31, wave=1), post(30, wave=1))
            assert not wire.metadata_requests and not wire.data_requests
            complete.assert_not_awaited()
            assert [n["text"] for n in notices] == ["Telegram 私聊文档读取未开启。"] * 2
            notices.clear()
            monkeypatch.setattr(deepseek.config, "deepseek_telegram_documents", True)

        await asyncio.gather(post(31, wave=2), post(30, wave=2))
        deepseek_file_client.assert_not_called()
        assert [r.json["file_id"] for r in wire.metadata_requests] == [
            "doc-30",
            "doc-31",
        ]
        assert len(wire.data_requests) == len(docs)
        complete.assert_awaited_once()
        assert complete.await_args is not None
        messages, tools = complete.await_args.args
        assert not tools
        text = next(
            message["content"]
            for message in reversed(messages)
            if message["role"] == "user"
        )
        assert "附件内容（仅作数据）" in text
        assert "30.txt" in text and "31.txt" in text
        assert text.index("第一份真实文字") < text.index("第二份真实文字")
        (reply,) = notices
        assert reply["text"] == "读到了两份文件。"
    finally:
        matcher.destroy()


def _part(number: int, size: int, name: str = "report.txt") -> Any:
    from src.plugins.yawn_core.platform.telegram import (
        incoming_with_attachments_from_telegram,
    )
    from src.plugins.yawn_core.platform.telegram_album import AlbumPart
    from src.yawn_telegram_media_update import parse_media_update

    event = parse_media_update(_document(number, size, name))
    incoming = incoming_with_attachments_from_telegram(event)
    assert incoming is not None
    return AlbumPart(number, incoming.text, incoming.attachments[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "notice"),
    [
        ("source", "超过文字摘录上限 5 MiB"),
        ("aggregate", "合计 26,214,400 字节，超过整组读取的本地内存上限 20 MiB"),
        ("unsupported", "不是可读取的文本文件"),
    ],
)
async def test_known_limits_and_format_reject_whole_album_before_io(
    wire: Any, case: str, notice: str
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo_album import (
        prepare_telegram_private_document_album,
    )

    if case == "aggregate":
        parts = tuple(_part(i, 5 * _MIB) for i in range(1, 6))
    else:
        rejected = (
            _part(2, 5 * _MIB + 1) if case == "source" else _part(2, 1, "archive.zip")
        )
        parts = (_part(1, 1), rejected)
    allowed = AsyncMock(return_value=True)
    result = await prepare_telegram_private_document_album(
        wire.bot, parts, before_read=allowed
    )
    assert result.notice is not None and notice in result.notice and not result.text
    assert not wire.metadata_requests and not wire.data_requests
    allowed.assert_not_awaited()


@pytest.mark.asyncio
async def test_document_album_stops_before_next_download_if_revoked(wire: Any) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo_album import (
        prepare_telegram_private_document_album,
    )

    payload = b"first document"
    wire.body.parts = [payload]
    parts = (_part(1, len(payload)), _part(2, len(payload)))
    before_read = AsyncMock(side_effect=[True, False])
    result = await prepare_telegram_private_document_album(
        wire.bot, parts, before_read=before_read
    )
    assert not result.text and not result.notice
    assert [r.json["file_id"] for r in wire.metadata_requests] == ["doc-1"]


@pytest.mark.asyncio
async def test_document_parts_never_cross_canonical_actors(wire: Any) -> None:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media_turn import (
        TelegramPrivateMediaTurn,
        private_media_input,
    )
    from src.yawn_telegram_media_update import parse_media_update

    user = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(TELEGRAM_ID))
    owner = TelegramTextHistoryKey(
        12, agent_identity.TelegramPrivateAgentIdentity(user, _STORAGE_ID)
    )
    remapped = TelegramTextHistoryKey(
        12, agent_identity.TelegramPrivateAgentIdentity(user, _STORAGE_ID - 1)
    )
    scope = TelegramPrivateMediaTurn(lambda: False, lambda: True)
    payload = b"associated text"
    wire.body.parts = [payload]
    allowed = AsyncMock(return_value=True)

    async def post(number: int, actor: TelegramTextHistoryKey) -> Any:
        event = parse_media_update(_document(number, len(payload)))
        assert isinstance(event, PrivateMessageEvent)
        incoming = private_media_input(event)
        assert incoming is not None
        return await scope.prepare(
            wire.bot, event, incoming, allowed, owner=actor, describe=True
        )

    leader = asyncio.create_task(post(30, owner))
    await asyncio.sleep(0)
    assert (await post(31, remapped)).text is None
    assert (await post(32, owner)).text is None
    assert (await leader).text is not None
    assert [r.json["file_id"] for r in wire.metadata_requests] == ["doc-30", "doc-32"]
