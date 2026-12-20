"""适配器运行状态。仅读取本进程的注册表，绝不输出连接配置或探测网络。"""

from __future__ import annotations

import re
from functools import singledispatch
from typing import TYPE_CHECKING, Any

from nonebot import get_adapters, get_driver
from nonebot.adapters import Bot  # noqa: TC002 - 连接钩子在注册时解析类型
from nonebot.adapters.onebot.v11 import Adapter as QQAdapter
from nonebot.adapters.onebot.v11 import Bot as QQBot
from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram import Bot as TelegramBot
from nonebot.drivers.fastapi import FastAPIWebSocket

from src.yawn_runtime import deployment
from src.yawn_telegram_adapter import Adapter as YawnTelegramAdapter

if TYPE_CHECKING:
    from nonebot.adapters import Adapter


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


@singledispatch
def adapter_status(adapter: Adapter) -> dict[str, Any]:
    """新适配器默认只报告连接数，接入账号信息时必须注册自己的安全投影。"""
    return _row(adapter.get_name(), enabled=True, bots=[
        {"account": "", "mode": "unknown"} for _bot in adapter.bots.values()
    ])


@adapter_status.register
def _qq_status(adapter: QQAdapter) -> dict[str, Any]:
    return _row("qq", enabled=True, bots=_qq_bots(adapter))


@adapter_status.register
def _telegram_status(adapter: TelegramAdapter) -> dict[str, Any]:
    return _row(
        "telegram",
        enabled=bool(adapter.adapter_config.telegram_bots),
        bots=_telegram_bots(adapter),
        last_error=_telegram_last_error(adapter),
    )


def platform_rows(adapters: dict[str, Adapter]) -> list[dict[str, Any]]:
    rows = {row["platform"]: row for row in map(adapter_status, adapters.values())}
    for key in ("qq", "telegram"):
        rows.setdefault(key, _row(key, enabled=False, bots=[]))
    return [rows.pop("qq"), rows.pop("telegram"), *rows.values()]


_connected_adapters: set[Adapter] = set()


@get_driver().on_bot_connect
async def _note_connection(bot: Bot) -> None:
    # 无预配置的反向连接只在首次上线时才能识别。短暂离线不能撤掉平台。
    _connected_adapters.add(bot.adapter)


def active_platforms() -> list[str]:
    """生效的平台范围和在线状态分开，临时断线不隐藏已配置的平台。"""
    mode = deployment().yawn_platforms
    if mode != "auto":
        return ["qq", "telegram"] if mode == "both" else [mode]
    adapters = get_adapters()
    qq = adapters.get(QQAdapter.get_name())
    tg = adapters.get(TelegramAdapter.get_name())
    telegram = isinstance(tg, TelegramAdapter) and bool(
        tg.adapter_config.telegram_bots or tg.bots
    )
    # OneBot 允许无配置反连，单注册一个空监听不能推断用户在用 QQ。
    configured = isinstance(qq, QQAdapter) and (
        qq.bots
        or qq in _connected_adapters
        or qq.onebot_config.onebot_access_token
        or qq.onebot_config.onebot_secret
        or qq.onebot_config.onebot_api_roots
        or qq.onebot_config.onebot_ws_urls
    )
    if telegram:
        return ["qq", "telegram"] if configured else ["telegram"]
    return ["qq"]


def selected_platforms(platform: str | None = None) -> list[str]:
    """筛选只会缩小部署范围；即使从旧书签进入，也不会重新启用其他平台。"""
    return [key for key in active_platforms() if platform in (None, "all", key)]
