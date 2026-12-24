"""Native private replies can resend only a fresh, scoped photo album."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram.event import Event, PrivateMessageEvent
from test_telegram_media_upload import _message, _success, clock, wire
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from nonebot.drivers import Request, Response

__all__ = ["chat", "clock", "pilot", "platform", "runtime", "wire"]

_ALBUM = "sample-native-album"
_SIZES = (3, 4)
_IDS = (30, 31)


def _photo(index: int, *, size: int | None = None) -> dict[str, Any]:
    msg = _update(text=None)["message"]
    msg.update(
        message_id=_IDS[index],
        media_group_id=_ALBUM,
        caption="/发回相册",
    )
    msg["photo"][0].update(
        file_id=f"photo_{index}", file_size=_SIZES[index] if size is None else size
    )
    return msg


def _command(quoted: dict[str, Any] | None) -> dict[str, Any]:
    raw = _update("/发回相册")
    raw["message"]["message_id"] = 45
    if quoted is not None:
        raw["message"]["reply_to_message"] = quoted
    return raw


def _parsed(quoted: dict[str, Any] | None) -> PrivateMessageEvent:
    event = Event.parse_event(_command(quoted))
    assert isinstance(event, PrivateMessageEvent)
    return event


@pytest.fixture
def source(wire: Any) -> tuple[Any, Any, Any]:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.platform.message import Attachment, AttachmentKind
    from src.plugins.yawn_core.platform.telegram_album import AlbumKey, AlbumPart
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )

    bot = wire[0]._bot
    identity = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(TELEGRAM_ID))
    actor = agent_identity.TelegramPrivateAgentIdentity(identity, _STORAGE_ID)
    return (
        TelegramTextHistoryKey(int(bot.self_id), actor),
        AlbumKey(int(bot.self_id), TELEGRAM_ID, _ALBUM),
        tuple(
            AlbumPart(
                number,
                "不得缓存的附件说明",
                Attachment(AttachmentKind.PHOTO, f"photo_{index}", _SIZES[index]),
            )
            for index, number in enumerate(_IDS)
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("chat", {"id": 101, "type": "private"}),
        ("from", {"id": 101, "first_name": "Other", "is_bot": False}),
        ("media_group_id", "another-album"),
        ("message_id", 45),
        ("has_protected_content", True),
        ("forward_origin", {"type": "hidden_user", "sender_user_name": "X", "date": 1}),
        (
            "photo",
            [
                {
                    "file_id": "another_photo",
                    "file_unique_id": "another",
                    "width": 1,
                    "height": 1,
                }
            ],
        ),
    ],
)
async def test_quote_must_match_exact_native_album_and_attachment(
    wire: Any, source: tuple[Any, Any, Any], key: str, value: object
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        album_export,
        attachment_export,
    )

    album = album_export.TelegramPrivateAlbumExport()
    owner, _, _ = source
    album.remember(*source)
    outbound, calls, _ = wire
    raw = _photo(0)
    raw[key] = value
    with pytest.raises(
        attachment_export.TelegramAttachmentExportNotice, match="请在 30 秒内"
    ):
        await album.send(
            outbound._bot,
            _parsed(raw),
            owner,
            before_attempt=AsyncMock(return_value=True),
        )
    assert not calls
    album.clear_scope(owner.bot_id, owner.actor.user)


@pytest.mark.asyncio
async def test_cancelled_collection_cannot_rebind_an_earlier_photo(
    wire: Any, source: tuple[Any, Any, Any]
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        attachment_export,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.media_turn import (
        TelegramPrivateMediaTurn,
        private_media_input,
    )

    owner, _, _ = source
    remapped = replace(
        owner, actor=replace(owner.actor, storage_user_id=_STORAGE_ID + 1)
    )
    outbound, calls, _ = wire
    bot = outbound._bot
    turn = TelegramPrivateMediaTurn(lambda: True)
    allowed = AsyncMock(return_value=True)

    async def collect(index: int, current: Any) -> None:
        event = Event.parse_event({"update_id": index, "message": _photo(index)})
        assert isinstance(event, PrivateMessageEvent)
        incoming = private_media_input(event)
        assert incoming is not None
        await turn.prepare(bot, event, incoming, allowed, owner=current, describe=False)

    first = asyncio.create_task(collect(0, owner))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    await collect(1, remapped)
    with pytest.raises(attachment_export.TelegramAttachmentExportNotice, match="请在"):
        await turn.album_export.send(
            bot, _parsed(_photo(1)), remapped, before_attempt=allowed
        )
    assert not calls


@pytest.mark.asyncio
async def test_expired_or_changed_account_never_reuses_candidates(
    wire: Any, source: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        album_export as module,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        attachment_export,
    )

    album = module.TelegramPrivateAlbumExport()
    owner, key, parts = source
    outbound, calls, _ = wire
    monkeypatch.setattr(module, "_RETENTION_SECONDS", 0)
    album.remember(owner, key, parts)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not album._candidates
    with pytest.raises(attachment_export.TelegramAttachmentExportNotice, match="请在"):
        await album.send(
            outbound._bot,
            _parsed(_photo(1)),
            owner,
            before_attempt=AsyncMock(return_value=True),
        )
    monkeypatch.setattr(module, "_RETENTION_SECONDS", 30)
    album.remember(owner, key, parts)
    remapped = replace(
        owner, actor=replace(owner.actor, storage_user_id=_STORAGE_ID + 1)
    )
    with pytest.raises(attachment_export.TelegramAttachmentExportNotice, match="请在"):
        await album.send(
            outbound._bot,
            _parsed(_photo(0)),
            remapped,
            before_attempt=AsyncMock(return_value=True),
        )
    assert not album._candidates and not calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sizes", "message"),
    [
        ((11 * 1024 * 1024, 4), "无法上传「photo-1.jpg」.*10 MiB"),
        ((21 * 1024 * 1024, 4), "无法下载「photo-1.jpg」.*20 MiB"),
        ((8 * 1024 * 1024,) * 3, "本地内存上限 20 MiB"),
        ((None, 4), "无法确认"),
    ],
)
async def test_preflights_per_photo_and_total_size_before_any_download(
    wire: Any,
    source: tuple[Any, Any, Any],
    monkeypatch: pytest.MonkeyPatch,
    sizes: tuple[int | None, ...],
    message: str,
) -> None:
    from dataclasses import replace

    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        album_export as module,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        attachment_export,
    )

    album = module.TelegramPrivateAlbumExport()
    owner, key, parts = source
    album.remember(
        owner,
        key,
        tuple(
            replace(
                parts[min(index, 1)],
                message_id=_IDS[0] + index,
                attachment=replace(parts[min(index, 1)].attachment, size_bytes=size),
            )
            for index, size in enumerate(sizes)
        ),
    )
    download = AsyncMock()
    monkeypatch.setattr(module.TelegramFileDownload, "download", download)
    outbound, calls, _ = wire
    with pytest.raises(attachment_export.TelegramAttachmentExportNotice, match=message):
        await album.send(
            outbound._bot,
            _parsed(_photo(0)),
            owner,
            before_attempt=AsyncMock(return_value=True),
        )
    download.assert_not_awaited()
    assert not calls


@pytest.mark.asyncio
async def test_authorization_revoked_after_downloads_blocks_album_at_wire(
    wire: Any, source: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import (
        TelegramOutboundAuthorizationError,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        album_export as module,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        attachment_export,
    )

    album = module.TelegramPrivateAlbumExport()
    owner, _, _ = source
    album.remember(*source)
    outbound, calls, _ = wire
    outbound._bot.bot_config.api_server = "https://api.telegram.org/"
    download = AsyncMock(side_effect=[b"abc", b"abcd"])
    monkeypatch.setattr(module.TelegramFileDownload, "download", download)
    guard = AsyncMock(side_effect=[True, True, True, False])
    with pytest.raises(TelegramOutboundAuthorizationError):
        await album.send(outbound._bot, _parsed(_photo(0)), owner, before_attempt=guard)
    assert download.await_count == len(_IDS) and not calls
    with pytest.raises(attachment_export.TelegramAttachmentExportNotice, match="请在"):
        await album.send(
            outbound._bot,
            _parsed(_photo(0)),
            owner,
            before_attempt=AsyncMock(return_value=True),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over_budget", [False, True], ids=["within-budget", "over-budget"]
)
async def test_registered_album_reply_checks_budget_then_sends_native_order(  # noqa: PLR0915
    pilot: Any,
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    clock: Any,
    *,
    over_budget: bool,
) -> None:
    from src.plugins.yawn_core.platform.telegram_rate_limit import TelegramOutboundPacer
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        album_export as delivery,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        media_turn as media,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.photo_album import (
        TelegramPreparedPhotoAlbum,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _, bot = pilot
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    bot.adapter._outbound_pacers[bot.self_id] = TelegramOutboundPacer(
        clock=clock.monotonic, sleep=clock.sleep
    )
    await enable()
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT": (
            f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        ),
        "YAWN_TELEGRAM_PRIVATE_PILOT_MEDIA": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_VISION": "1",
        "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
    }
    calls: list[tuple[str, Request]] = []
    ordinary_ready = asyncio.Event()
    release_ordinary = asyncio.Event()
    photos = [
        _photo(index, size=8 * 1024 * 1024 if over_budget else None) for index in (0, 1)
    ]
    if over_budget:
        third = _photo(0, size=8 * 1024 * 1024)
        third["message_id"] = _IDS[-1] + 1
        third["photo"][0]["file_id"] = "photo_2"
        photos.append(third)

    async def ordinary(
        _bot: object, parts: tuple[Any, ...], **_kwargs: Any
    ) -> TelegramPreparedPhotoAlbum:
        assert [part.message_id for part in parts] == [
            photo["message_id"] for photo in photos
        ]
        ordinary_ready.set()
        await release_ordinary.wait()
        return TelegramPreparedPhotoAlbum(notice="普通照片处理路径")

    async def request(_adapter: object, setup: Request) -> Response:
        method = setup.url.path.rsplit("/", 1)[-1]
        calls.append((method, setup))
        if method == "sendMediaGroup":
            return _success([_message(i, TELEGRAM_ID) for i in (91, 92)])
        return _success(_message(93, TELEGRAM_ID))

    download = AsyncMock(side_effect=[b"abc", b"wxyz"])
    monkeypatch.setattr(type(bot.adapter), "request", request)
    monkeypatch.setattr(media, "prepare_telegram_private_photo_album", ordinary)
    monkeypatch.setattr(delivery.TelegramFileDownload, "download", download)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=AsyncMock()
    )
    assert matcher is not None

    async def dispatch(raw: dict[str, Any]) -> None:
        await bot.adapter._Adapter__handle_update(bot, deepcopy(raw))

    ingests = asyncio.gather(
        *(
            dispatch({"update_id": index, "message": photo})
            for index, photo in reversed(list(enumerate(photos)))
        )
    )
    try:
        await asyncio.wait_for(ordinary_ready.wait(), timeout=5)
        assert not calls
        download.assert_not_awaited()
        await dispatch(_command(photos[0]))
        if over_budget:
            assert [method for method, _ in calls] == ["sendMessage"]
            notice = calls[0][1].json["text"]
            assert "合计 25,165,824 字节" in notice
            assert "本地内存上限 20 MiB（20,971,520 字节）" in notice
            assert "/发回附件" in notice
            assert "下载上限" not in notice
            download.assert_not_awaited()
            return
        assert [item[0] for item in calls] == ["sendMediaGroup"]
        request_data = calls[0][1]
        assert request_data.data is not None and request_data.files is not None
        assert request_data.data["chat_id"] == str(TELEGRAM_ID)
        assert [item["type"] for item in json.loads(request_data.data["media"])] == [
            "photo",
            "photo",
        ]
        assert [file[1][1] for file in request_data.files] == [b"abc", b"wxyz"]
        assert [call.args[0] for call in download.await_args_list] == [
            "photo_0",
            "photo_1",
        ]
        await dispatch(_command(_photo(1)))
        assert calls[-1][0] == "sendMessage"
        assert "回复" in calls[-1][1].json["text"]
        assert download.await_count == len(_IDS)
    finally:
        release_ordinary.set()
        await ingests
        matcher.destroy()
    assert calls[-1][1].json["text"] == "普通照片处理路径"
