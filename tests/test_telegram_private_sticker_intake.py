"""Local, explicitly quoted sticker collection through the registered matcher."""

from __future__ import annotations

import asyncio
import gzip
import json
import shutil
import subprocess
from copy import deepcopy
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
import pytest_asyncio
from test_telegram_animation_transcode import _GIF
from test_telegram_media_upload import _message, _success
from test_telegram_private_attachment_export import _ID, _reply
from test_telegram_private_sticker import _WEBP
from test_telegram_private_sticker_command import _PNG, _directory, _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from nonebot.drivers import Request, Response

__all__ = ["chat", "pilot", "platform", "runtime"]

_FLAG = "YAWN_TELEGRAM_PRIVATE_STICKER_INTAKE"
_ENROLLMENT = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
_TEXT = "/收藏表情 眨眼 | 开心 俏皮"


def _collect(text: str = _TEXT) -> dict[str, Any]:
    update = _reply("photo")
    update["message"]["text"] = text
    update["message"]["reply_to_message"]["photo"][0]["file_size"] = len(_PNG)
    return update


@pytest_asyncio.fixture
async def collection(
    pilot: Any,
    chat: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[Any, dict[str, str], Path, AsyncMock, list[Request]]]:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_intake as collect,
    )
    from src.plugins.yawn_core.yawn_agent.stickers import intake as sticker_intake
    from src.plugins.yawn_core.yawn_agent.stickers.policy import StickerSettings
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(collect, "load_settings", StickerSettings)
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        _ENROLLMENT: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
        "YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND": "1",
        _FLAG: "1",
    }
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    own = _directory(tmp_path, _scope(bot.self_id))
    own.mkdir(parents=True)
    index = own / "index.json"
    index.write_text('{"stickers":[],"format_note":"keep"}', encoding="utf-8")

    downloads = AsyncMock(return_value=_PNG)
    monkeypatch.setattr(collect.TelegramFileDownload, "download", downloads)
    model = AsyncMock(
        side_effect=AssertionError("no online model may receive the photo")
    )
    monkeypatch.setattr(sticker_intake, "label_image", model)
    sent: list[Request] = []

    async def request(_adapter: object, setup: Request) -> Response:
        sent.append(setup)
        return _success(_message(91, TELEGRAM_ID))

    monkeypatch.setattr(type(bot.adapter), "request", request)
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=model
    )
    assert matcher is not None
    try:
        yield bot, config, index, downloads, sent
        model.assert_not_awaited()
    finally:
        matcher.destroy()


@pytest.mark.asyncio
async def test_explicit_collection_saves_labels_to_own_review_queue(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.yawn_agent.stickers.library import (
        read_scoped_private_stickers,
    )

    bot, _settings, index, download, sent = collection
    qq = tmp_path / "reactions"
    qq.mkdir()
    (qq / "index.json").write_text('{"stickers":[]}', encoding="utf-8")
    other = _directory(tmp_path, _scope(bot.self_id, user=TELEGRAM_ID + 1))
    other.mkdir(parents=True)
    (other / "index.json").write_text('{"stickers":[]}', encoding="utf-8")
    await bot.adapter._Adapter__handle_update(bot, _collect())
    (receipt,) = sent
    assert receipt.json is not None and "待审核" in receipt.json["text"]
    assert download.await_args is not None and download.await_args.args == (_ID,)
    payload = json.loads(index.read_bytes())
    (item,) = payload["stickers"]
    assert item["status"] == "pending" and item["name"] == "眨眼"
    assert item["tags"] == ["开心", "俏皮"] and "origin" not in item
    assert payload["format_note"] == "keep"
    assert (index.parent / item["file"]).read_bytes() == _PNG
    assert not read_scoped_private_stickers(index.parent)

    await bot.adapter._Adapter__handle_update(
        bot, _collect("/收藏表情 新名字 | 新标签")
    )
    assert json.loads(index.read_bytes()) == payload
    assert sent[-1].json is not None and "原状态未改变" in sent[-1].json["text"]
    await bot.adapter._Adapter__handle_update(bot, _update("/表情 眨眼"))
    assert not any(request.url.path.endswith("/sendPhoto") for request in sent)

    # Only a separate operator decision can make the pending record sendable.
    item["status"] = "active"
    index.write_text(json.dumps(payload), encoding="utf-8")
    await bot.adapter._Adapter__handle_update(bot, _update("/表情 眨眼"))
    assert sent[-1].url.path.endswith("/sendPhoto")
    assert all(
        (path / "index.json").read_text(encoding="utf-8") == '{"stickers":[]}'
        for path in (qq, other)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "disabled",
        "foreign",
        "forwarded",
        "protected",
        "album",
        "caption",
        "unprovisioned",
    ],
)
async def test_only_explicit_own_unprotected_photo_can_be_downloaded(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]], case: str
) -> None:
    bot, config, index, download, _sent = collection
    original = index.read_bytes()
    update = _collect()
    source = update["message"]["reply_to_message"]
    if case == "disabled":
        del config[_FLAG]
    elif case == "foreign":
        source["from"]["id"] = TELEGRAM_ID + 1
    elif case == "forwarded":
        source["forward_origin"] = {
            "type": "hidden_user",
            "sender_user_name": "Other",
            "date": 1,
        }
    elif case == "protected":
        source["has_protected_content"] = True
    elif case == "album":
        source["media_group_id"] = "42"
    elif case == "caption":
        update = deepcopy(_update(None))
        update["message"]["caption"] = _TEXT
    else:
        index.unlink()
    await bot.adapter._Adapter__handle_update(bot, update)
    download.assert_not_awaited()
    if case != "unprovisioned":
        assert index.read_bytes() == original


@pytest.mark.asyncio
async def test_rechecking_enrollment_after_download_prevents_persistence(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
) -> None:
    bot, config, index, download, sent = collection
    original = index.read_bytes()

    async def remap(*_args: Any, **_kwargs: Any) -> bytes:
        config[_ENROLLMENT] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
        return _PNG

    download.side_effect = remap
    await bot.adapter._Adapter__handle_update(bot, _collect())
    download.assert_awaited_once()
    assert list(index.parent.iterdir()) == [index]
    assert index.read_bytes() == original and not sent


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["index_write", "not_static"])
async def test_failed_collection_has_no_index_change_or_orphan_photo(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    from src.plugins.yawn_core.yawn_agent.stickers import library as sticker_library

    bot, _, index, download, sent = collection
    original = index.read_bytes()
    if failure == "index_write":
        monkeypatch.setattr(
            sticker_library, "_write_scoped_sticker_index", lambda *_: False
        )
    else:
        download.return_value = b"not a static photo"
    await bot.adapter._Adapter__handle_update(bot, _collect())
    (notice,) = sent
    assert notice.json is not None and "待审核" not in notice.json["text"]
    assert list(index.parent.iterdir()) == [index] and index.read_bytes() == original


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["animation", "document"])
@pytest.mark.parametrize("valid", [True, False])
async def test_quoted_gif_uses_the_same_pending_collection(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
    kind: str,
    *,
    valid: bool,
) -> None:
    bot, _, index, download, sent = collection
    update = _reply(kind)
    update["message"]["text"] = _TEXT
    native = update["message"]["reply_to_message"][kind]
    native.update(file_name="wink.gif", mime_type="image/gif", file_size=len(_GIF))
    download.return_value = _GIF if valid else _PNG

    await bot.adapter._Adapter__handle_update(bot, update)

    download.assert_awaited_once_with(_ID, file_name="wink.gif", size_bytes=len(_GIF))
    (reply,) = sent
    rows = json.loads(index.read_text(encoding="utf-8"))["stickers"]
    if valid:
        (row,) = rows
        assert row["name"] == "眨眼" and row["status"] == "pending"
        assert set(row["tags"]) == {"开心", "俏皮"}
        (saved,) = index.parent.glob("*.gif")
        assert saved.read_bytes() == _GIF
        assert "待审核" in reply.json["text"]
    else:
        assert not rows and not list(index.parent.glob("*.gif"))
        assert "未保存" in reply.json["text"]


def _collect_native_sticker(*, animated: bool = False) -> dict[str, Any]:
    update = _collect()
    source = update["message"]["reply_to_message"]
    del source["photo"]
    source["sticker"] = {
        "file_id": _ID,
        "file_unique_id": "unique",
        "file_size": len(_WEBP),
        "width": 16,
        "height": 16,
        "type": "regular",
        "is_animated": animated,
        "is_video": False,
        "emoji": "🐈",
    }
    return update


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="optional ffmpeg absent")
async def test_real_static_sticker_is_converted_and_uses_existing_photo_send(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
) -> None:
    from src.plugins.yawn_core.yawn_agent.stickers.meta import image_info

    bot, _, index, download, sent = collection
    download.return_value = _WEBP
    await bot.adapter._Adapter__handle_update(bot, _collect_native_sticker())
    download.assert_awaited_once_with(
        _ID, file_name="sticker.webp", size_bytes=len(_WEBP)
    )
    payload = json.loads(index.read_bytes())
    (row,) = payload["stickers"]
    assert row["status"] == "pending" and row["name"] == "眨眼"
    info = image_info((index.parent / row["file"]).read_bytes())
    source = image_info(_WEBP)
    assert info.kind == "png" and (info.width, info.height) == (
        source.width,
        source.height,
    )
    row["status"] = "active"
    index.write_text(json.dumps(payload), encoding="utf-8")
    await bot.adapter._Adapter__handle_update(bot, _update("/表情 眨眼"))
    assert sent[-1].url.path.endswith("/sendPhoto")


def _tgs_document() -> dict[str, Any]:
    def value(k: Any) -> dict[str, Any]:
        return {"a": 0, "k": k}

    return {
        "v": "5.7.1",
        "fr": 60,
        "ip": 0,
        "op": 60,
        "w": 512,
        "h": 512,
        "layers": [
            {
                "ddd": 0,
                "ind": 1,
                "ty": 4,
                "nm": "test circle",
                "ks": {
                    "a": value([0, 0, 0]),
                    "s": value([100, 100, 100]),
                    "r": value(0),
                    "o": value(100),
                    "p": {
                        "a": 1,
                        "k": [
                            {"t": 0, "s": [80, 256, 0], "h": 1},
                            {"t": 30, "s": [400, 256, 0], "h": 1},
                            {"t": 60, "s": [400, 256, 0]},
                        ],
                    },
                },
                "shapes": [
                    {"ty": "el", "p": value([0, 0]), "s": value([96, 96]), "d": 1},
                    {"ty": "fl", "c": value([1, 0.2, 0.1, 1]), "o": value(100), "r": 1},
                ],
                "ip": 0,
                "op": 60,
                "st": 0,
                "sr": 1,
                "bm": 0,
            }
        ],
        "assets": [],
    }


def _native_tgs(data: bytes) -> dict[str, Any]:
    event = _collect_native_sticker(animated=True)
    event["message"]["reply_to_message"]["sticker"].update(
        file_size=len(data), width=512, height=512
    )
    return event


@pytest.mark.asyncio
async def test_animated_native_sticker_is_not_downloaded_without_codec(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_intake as intake,
    )

    monkeypatch.setattr(intake, "tgs_renderer_available", AsyncMock(return_value=False))
    bot, _, index, download, sent = collection
    before = index.read_bytes()
    await bot.adapter._Adapter__handle_update(bot, _native_tgs(b"example"))
    assert index.read_bytes() == before
    download.assert_not_awaited()
    assert "未下载" in sent[-1].json["text"]


@pytest.mark.asyncio
async def test_real_animated_tgs_uses_shared_review_and_gif_send(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_transcode,
    )

    if not await sticker_transcode.tgs_renderer_available():
        pytest.skip("optional rlottie and ffmpeg absent")
    bot, _, index, download, sent = collection
    data = gzip.compress(json.dumps(_tgs_document()).encode())
    download.return_value = data
    await bot.adapter._Adapter__handle_update(bot, _native_tgs(data))
    download.assert_awaited_once_with(
        _ID, file_name="sticker.tgs", size_bytes=len(data)
    )
    assert "待审核" in sent[-1].json["text"]
    payload = json.loads(index.read_bytes())
    (item,) = payload["stickers"]
    assert item["status"] == "pending" and item["tags"] == ["开心", "俏皮"]
    gif = (index.parent / item["file"]).read_bytes()
    decoded = await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "gif",
            "-i",
            "pipe:0",
            "-pix_fmt",
            "rgba",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        input=gif,
        capture_output=True,
        check=True,
    )
    frames = decoded.stdout
    frame_size = 256 * 256 * 4
    min_expected, max_expected, opaque_alpha = 12, 16, 255
    assert min_expected <= len(frames) // frame_size <= max_expected
    assert frames[:frame_size] != frames[-frame_size:]
    assert max(frames[3:frame_size:4]) == opaque_alpha
    assert min(frames[3:frame_size:4]) == 0
    item["status"] = "active"
    index.write_text(json.dumps(payload), encoding="utf-8")
    await bot.adapter._Adapter__handle_update(bot, _update("/表情 眨眼"))
    assert sent[-1].url.path.endswith("/sendAnimation")


def test_tgs_vector_input_bounds_and_external_assets() -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import tgs_renderer

    def gz(doc: dict[str, Any]) -> bytes:
        return gzip.compress(json.dumps(doc).encode())

    doc = _tgs_document()
    assert tgs_renderer._vector_document(gz(doc)) is not None
    assert tgs_renderer._vector_document(gz({**doc, "op": 181})) is None
    assert tgs_renderer._vector_document(gz({**doc, "w": 1024})) is None
    assert tgs_renderer._vector_document(gz({**doc, "padding": "a" * 600_000})) is None
    assert (
        tgs_renderer._vector_document(gz({**doc, "assets": [{"p": "https://example.invalid/a"}]}))
        is None
    )
    assert tgs_renderer._vector_document(gz({**doc, "layers": [{"ty": 2}]})) is None


@pytest.fixture
def native_webm(tmp_path: Path) -> bytes:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("optional Telegram media codecs not installed")
    target = tmp_path / "synthetic.webm"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=512x64:rate=12",
            "-t",
            "0.6",
            "-an",
            "-c:v",
            "libvpx-vp9",
            "-threads",
            "1",
            str(target),
        ],
        check=True,
        timeout=15,
    )
    return target.read_bytes()


@pytest.mark.asyncio
async def test_native_vp9_sticker_uses_the_existing_gif_library_and_send(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
    native_webm: bytes,
) -> None:
    from src.plugins.yawn_core.yawn_agent.stickers.meta import image_info

    bot, _, index, download, sent = collection
    update = _collect_native_sticker()
    sticker = update["message"]["reply_to_message"]["sticker"]
    sticker.update(is_video=True, file_size=len(native_webm), width=512, height=64)
    download.return_value = native_webm

    await bot.adapter._Adapter__handle_update(bot, update)

    download.assert_awaited_once_with(
        _ID, file_name="sticker.webm", size_bytes=len(native_webm)
    )
    (receipt,) = sent
    assert receipt.json is not None and "待审核" in receipt.json["text"]
    payload = json.loads(index.read_bytes())
    (item,) = payload["stickers"]
    assert item["tags"] == ["开心", "俏皮"]
    assert item["status"] == "pending"
    saved = (index.parent / item["file"]).read_bytes()
    info = image_info(saved)
    assert info.kind == "gif" and (info.width, info.height) == (512, 64)
    assert saved[:6] in (b"GIF87a", b"GIF89a")
    item["status"] = "active"
    index.write_text(json.dumps(payload), encoding="utf-8")
    await bot.adapter._Adapter__handle_update(bot, _update("/表情 眨眼"))
    assert sent[-1].url.path.endswith("/sendAnimation")


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [None, 256 * 1024 + 1])
async def test_webm_without_bounded_size_is_not_downloaded(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
    size: int | None,
) -> None:
    bot, _, index, download, sent = collection
    before = index.read_bytes()
    update = _collect_native_sticker()
    sticker = update["message"]["reply_to_message"]["sticker"]
    sticker.update(is_video=True, file_size=size)
    await bot.adapter._Adapter__handle_update(bot, update)
    download.assert_not_awaited()
    assert index.read_bytes() == before
    assert sent[-1].json is not None and "未收藏" in sent[-1].json["text"]


@pytest.mark.asyncio
async def test_native_sticker_metadata_does_not_make_invalid_bytes_a_video(
    collection: tuple[Any, dict[str, str], Path, AsyncMock, list[Request]],
) -> None:
    bot, _, index, download, sent = collection
    update = _collect_native_sticker()
    update["message"]["reply_to_message"]["sticker"]["is_video"] = True
    download.return_value = _WEBP
    await bot.adapter._Adapter__handle_update(bot, update)
    assert not json.loads(index.read_bytes())["stickers"]
    assert sent[-1].json is not None and "无法转换" in sent[-1].json["text"]


@pytest.mark.parametrize(
    ("change", "duration", "extra_tracks"),
    [
        ({"codec_name": "vp8"}, 1.0, []),
        ({"width": 513}, 1.0, []),
        ({"r_frame_rate": "31/1"}, 1.0, []),
        ({}, 3.1, []),
        ({}, 1.0, [{"codec_type": "audio"}]),
    ],
)
def test_probe_rejects_nonsticker_video_details(
    platform: Any,  # noqa: ARG001 - initializes the real Agent package
    change: dict[str, Any],
    duration: float,
    extra_tracks: list[dict[str, Any]],
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        sticker_transcode,
    )

    video = {
        "codec_name": "vp9",
        "codec_type": "video",
        "width": 512,
        "height": 64,
        "r_frame_rate": "12/1",
    }
    details = {
        "streams": [{**video, **change}, *extra_tracks],
        "format": {"duration": duration},
    }
    assert not sticker_transcode._is_video_sticker(json.dumps(details).encode())
