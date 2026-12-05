"""Startup self-check through the real adapter with fake Bot API responses."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from nonebot.adapters.telegram import Adapter as Upstream
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.config import Config, Env
from nonebot.drivers import Request, Response, combine_driver
from nonebot.drivers.fastapi import Driver
from nonebot.drivers.httpx import Mixin as HttpxMixin

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.yawn_telegram_adapter import Adapter

_SYNTHETIC_BOT = 12345
_GROUP_A = -777
_GROUP_B = -888


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("", "not_configured"),
        ("not-a-group", "unknown"),
        (f"{_GROUP_A},{_GROUP_B}", "not_admin"),
    ],
)
@pytest.mark.asyncio
async def test_startup_self_check_uses_only_explicit_groups(
    monkeypatch: pytest.MonkeyPatch, configured: str, expected: str
) -> None:
    monkeypatch.setenv("TELEGRAM_SELF_CHECK_GROUP_IDS", configured)
    driver = combine_driver(Driver, HttpxMixin)(Env(), Config(_env_file=None))
    adapter = Adapter(driver)
    bot = Bot(
        adapter, str(_SYNTHETIC_BOT), config=BotConfig(token=f"{_SYNTHETIC_BOT}:stub")
    )
    calls: list[tuple[str, Any]] = []
    target = {"id": _SYNTHETIC_BOT, "first_name": "Stub", "is_bot": True}

    async def no_network(_adapter: Any, req: Request) -> Response:
        method = req.url.path.rsplit("/", 1)[-1]
        calls.append((method, req.json))
        if method == "getMe":
            value = {**target, "can_read_all_group_messages": False}
        else:
            assert method == "getChatMember" and isinstance(req.json, dict)
            assert int(req.json["user_id"]) == _SYNTHETIC_BOT
            group = int(req.json["chat_id"])
            assert group in {_GROUP_A, _GROUP_B}
            value = (
                {"status": "creator", "user": target, "is_anonymous": False}
                if group == _GROUP_A
                else {"status": "member", "user": target}
            )
        return Response(200, content=json.dumps({"result": value}))

    monkeypatch.setattr(Upstream, "request", no_network)
    assert adapter.startup_self_check(bot.self_id) is None
    await bot.get_me()
    if required := adapter._startup_check_tasks.get(bot.self_id):
        await asyncio.wait_for(required, timeout=3)
    assert adapter.startup_self_check(bot.self_id) == ("enabled", expected)
    # Repeated reads cannot launch more group checks or introduce group data in output.
    await bot.get_me()
    groups = [
        int(data["chat_id"]) for method, data in calls if method == "getChatMember"
    ]
    assert sorted(groups) == ([_GROUP_B, _GROUP_A] if expected == "not_admin" else [])
    assert adapter.startup_self_check("another_bot") is None
    await adapter._cancel_startup_checks()
