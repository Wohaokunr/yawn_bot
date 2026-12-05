"""Admin-only, read-only projection of the adapters registered in this process."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter
from nonebot import get_adapters
from nonebot.adapters.onebot.v11 import Adapter as QQAdapter
from nonebot.adapters.onebot.v11 import Bot as QQBot
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram import Bot as TelegramBot
from nonebot.drivers.fastapi import FastAPIWebSocket

from src.yawn_telegram_adapter import Adapter as YawnTelegramAdapter

from .config import API_PATH
from .deps import AdminReadSession, ok

router = APIRouter(prefix=API_PATH)

_QQ_ID = re.compile(r"[1-9][0-9]{0,19}")
_TG_USERNAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{4,31}")


_TELEGRAM_CONNECTION_ERRORS = frozenset(
    {"transport_error", "credentials_rejected", "polling_conflict", "upstream_error"}
)


def _row(
    platform: str,
    *,
    enabled: bool,
    bots: list[dict[str, str]],
    last_error: str | None = None,
) -> dict[str, Any]:
    return {
        "platform": platform,
        "enabled": enabled,
        "online": bool(bots),
        "bots": sorted(bots, key=lambda b: (b["account"], b["mode"])),
        "lastError": last_error,
    }


def _qq_bots(adapter: QQAdapter) -> list[dict[str, str]]:
    return [
        {
            "account": bot.self_id if _QQ_ID.fullmatch(bot.self_id) else "",
            # The same adapter can also connect via forward WS or HTTP.
            "mode": "reverse_ws"
            if isinstance(adapter.connections.get(bot.self_id), FastAPIWebSocket)
            else "unknown",
        }
        for bot in adapter.bots.values()
        if isinstance(bot, QQBot) and bot.adapter is adapter
    ]


def _startup_fields(check: object) -> dict[str, str]:
    match check:
        case (privacy, admin) if isinstance(check, tuple):
            fields: dict[str, str] = {}
            if isinstance(privacy, str) and privacy in (
                "disabled",
                "enabled",
                "unknown",
            ):
                fields["privacyMode"] = privacy
            if isinstance(admin, str) and admin in (
                "not_configured",
                "admin",
                "not_admin",
                "unknown",
            ):
                fields["groupAdmin"] = admin
            return fields
        case _:
            return {}


def _telegram_bots(adapter: TelegramAdapter) -> list[dict[str, str]]:
    bots: list[dict[str, str]] = []
    for bot in adapter.bots.values():
        if not isinstance(bot, TelegramBot) or bot.adapter is not adapter:
            continue
        row = {
            "account": bot.username
            if bot.username and _TG_USERNAME.fullmatch(bot.username)
            else "",
            "mode": "webhook" if bot.bot_config.is_webhook else "polling",
        }
        if isinstance(adapter, YawnTelegramAdapter):
            row.update(_startup_fields(adapter.startup_self_check(bot.self_id)))
        bots.append(row)
    return bots


def _allowlisted_connection_error(code: object) -> str | None:
    if isinstance(code, str) and code in _TELEGRAM_CONNECTION_ERRORS:
        return code
    return None


def _telegram_last_error(adapter: object) -> str | None:
    if not isinstance(adapter, YawnTelegramAdapter):
        return None
    return _allowlisted_connection_error(adapter.last_connection_error)


@router.get("/platform-status")
async def get_platform_status(_session: AdminReadSession) -> dict[str, Any]:
    """Report registered connections without probing either platform."""
    adapters = get_adapters()
    qq = adapters.get(QQAdapter.get_name())
    telegram = adapters.get(TelegramAdapter.get_name())
    qq_loaded = isinstance(qq, QQAdapter)
    tg_loaded = isinstance(telegram, TelegramAdapter)
    return ok(
        {
            "platforms": [
                _row("qq", enabled=qq_loaded, bots=_qq_bots(qq) if qq_loaded else []),
                _row(
                    "telegram",
                    enabled=tg_loaded and bool(telegram.adapter_config.telegram_bots),
                    bots=_telegram_bots(telegram) if tg_loaded else [],
                    last_error=_telegram_last_error(telegram),
                ),
            ]
        }
    )
