"""The WebUI approves only the explicitly enrolled Telegram catalog and exact asset."""

from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_telegram_private_sticker_command import _PNG, _directory, _index, _scope
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["chat", "pilot", "platform", "runtime"]


@pytest.mark.asyncio
async def test_preview_and_approve_only_one_enrolled_pending_sticker(
    pilot: Any, chat: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: "Path"
) -> None:
    from src.plugins.yawn_core.webui import deps
    from src.plugins.yawn_core.webui import telegram_private_access as review
    from src.plugins.yawn_core.yawn_agent.stickers.library import (
        digest_of,
        read_scoped_private_stickers,
    )

    _, enable, _, bot = pilot
    await enable()
    monkeypatch.setattr(review, "get_session", chat.factory)
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT", "1")
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_STICKER_INTAKE", "1")
    key = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    monkeypatch.setenv(key, f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}")
    root = _directory(tmp_path, _scope(bot.self_id))
    metadata: dict[str, object] = {"status": "pending", "sha256": digest_of(_PNG)}
    _index(root, fields=metadata)
    other = _directory(tmp_path, _scope(bot.self_id, user=TELEGRAM_ID + 1))
    _index(other, fields=metadata)
    qq_root = tmp_path / "reactions"
    _index(qq_root, fields=metadata)

    app = FastAPI()
    app.include_router(review.router)
    base = f"{review.API_PATH}/telegram-private-access/{bot.self_id}"
    path = f"{base}/{TELEGRAM_ID}/stickers"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as api:
        assert (await api.get(path)).is_error
        app.dependency_overrides[deps.admin_read_session] = lambda: None
        response = await api.get(path)
        assert response.is_success
        assert response.json()["data"]["platform"] == "telegram"
        (item,) = response.json()["data"]["items"]
        assert set(item) == {"ref", "name", "tags"}
        ref = item["ref"]
        assert (await api.get(f"{path}/{ref}")).content == _PNG
        assert (await api.get(f"{base}/{TELEGRAM_ID + 1}/stickers")).is_error
        approve = f"{path}/{ref}/approve"
        assert (await api.post(approve)).is_error
        assert not read_scoped_private_stickers(root)
        app.dependency_overrides[deps.admin_write_session] = lambda: None
        monkeypatch.setenv(key, f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}")
        assert (await api.post(approve)).is_error
        monkeypatch.setenv(key, f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}")
        assert (await api.post(approve)).json()["data"] == {"approved": True}
        assert (await api.post(approve)).is_error
        assert (await api.get(path)).json()["data"]["items"] == []
    (approved,) = read_scoped_private_stickers(root)
    assert approved.status == "active"
    assert not read_scoped_private_stickers(other)
    assert not read_scoped_private_stickers(qq_root)
