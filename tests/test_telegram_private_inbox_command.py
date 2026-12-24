"""Exercise the registered inbox command with offline Telegram and sandbox wires."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.telegram import Adapter as SDKAdapter
from test_telegram_ai_chat import chat
from test_telegram_media_upload import _message, _success, clock, platform, wire
from test_telegram_private_attachment_export import (
    _BODY,
    _file_result,
    _reply,
    downloads,
)
from test_telegram_private_inbox_backend import inbox
from test_telegram_private_transport import TELEGRAM_ID

if TYPE_CHECKING:
    import httpx

__all__ = ["chat", "clock", "downloads", "inbox", "platform", "wire"]

_STORAGE_ID = -170


def _inbox_reply() -> dict[str, Any]:
    update = _reply()
    update["message"]["text"] = "/文件入箱"
    update["message"]["reply_to_message"]["document"]["file_name"] = "report.csv"
    return update


@pytest.mark.asyncio
async def test_registered_inbox_checks_opt_in_and_owner(  # noqa: PLR0915
    chat: Any,
    inbox: Any,
    wire: Any,
    downloads: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    private, policy, health, uploaded = inbox
    outbound, requests, responses = wire
    bot = outbound._bot
    bot.adapter.driver = nonebot.get_driver()
    bot.username = "YawnBot"
    # The chat fixture wires a default SDK client; use the isolated wire for this Bot.
    monkeypatch.setattr(type(bot.adapter), "request", SDKAdapter.request)
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    async with chat.factory() as db:
        db.add(
            chat.user(
                user_id=_STORAGE_ID,
                platform_id=str(TELEGRAM_ID),
                platform="telegram",
            )
        )
        await db.commit()

    enrollment = "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT"
    config = {
        "YAWN_TELEGRAM_PRIVATE_PILOT": "1",
        enrollment: f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}",
    }
    model = AsyncMock()
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, environ=config, complete=model
    )
    assert matcher is not None

    async def dispatch(update: dict[str, Any]) -> None:
        await bot.adapter._Adapter__handle_update(bot, update)

    try:
        await dispatch(_inbox_reply())
        config["YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_INBOX"] = "1"
        config[enrollment] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
        await dispatch(_inbox_reply())
        health.assert_not_awaited()
        assert not requests and not downloads

        config[enrollment] = f"{bot.self_id}:{TELEGRAM_ID}:{_STORAGE_ID}"
        foreign = _inbox_reply()
        foreign["message"]["reply_to_message"]["from"]["id"] += 1
        responses.append(_success(_message(43, TELEGRAM_ID)))
        await dispatch(foreign)
        assert "请回复你自己" in requests.pop().json["text"]
        health.assert_not_awaited()
        assert not downloads

        responses.extend(
            (_success(_file_result()), _success(_message(44, TELEGRAM_ID)))
        )
        await dispatch(_inbox_reply())
        assert [entry.url.path.rsplit("/", 1)[-1] for entry in requests] == [
            "getFile",
            "sendMessage",
        ]
        assert requests[-1].json["chat_id"] == str(TELEGRAM_ID)
        assert "sandbox:inbox/report.csv" in requests[-1].json["text"]
        uploaded.assert_awaited_once_with(
            "tc-64--aa",
            "inbox/report.csv",
            _BODY,
            quota_mb=policy.load_settings().private_disk_quota_mb,
            overwrite=False,
        )
        assert policy.private_inbox_bytes("tc-64--aa") == len(_BODY)
        assert policy.private_usage(_STORAGE_ID)["inbox_bytes"] == 0
        assert policy.private_usage(TELEGRAM_ID)["inbox_bytes"] == 0

        requests.clear()
        # The known limit must be caught before getFile, retaining the original name.
        oversize = _inbox_reply()
        document = oversize["message"]["reply_to_message"]["document"]
        document["file_size"] = 20 * 1024 * 1024 + 1
        responses.append(_success(_message(45, TELEGRAM_ID)))
        await dispatch(oversize)
        (notice,) = requests
        assert notice.url.path.endswith("/sendMessage")
        assert "无法下载「report.csv」" in notice.json["text"]
        assert "上限 20 MiB" in notice.json["text"]
        assert len(downloads) == 1 and uploaded.await_count == 1
        assert private.workspace_for_user(_STORAGE_ID) != "tc-64--aa"
        model.assert_not_awaited()
    finally:
        matcher.destroy()
