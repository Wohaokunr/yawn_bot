"""Current user's Telegram My Space, never the QQ password or device store."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any

from nonebot import get_bots
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core import webui_devices
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.yawn_telegram_adapter import Adapter

from . import telegram_web_login as web
from .telegram_private_attachment_export import _original
from .telegram_private_profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    save_login_alert,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .telegram_private_history import TelegramTextHistoryKey

_STATUS = {"设备", "登录状态", "状态", "在线", "devices", "提醒"}
_EXIT = {"下线", "退出", "退出所有设备", "logout"}
_ALERTS = {"提醒 每次": "always", "提醒 关闭": "off"}


def _preferences(scope: TelegramTextHistoryKey) -> str:
    from .telegram_private_pilot_bootstrap import telegram_private_profile_root

    root = telegram_private_profile_root(os.environ)
    if root is None:
        return "off"
    raw = read_telegram_private_record(root, scope, TelegramPrivateRecord.WEB_ALERT)
    return "always" if webui_devices.alert_mode_of(raw) == "always" else "off"


def account_view(scope: TelegramTextHistoryKey, action: str) -> dict[str, Any]:
    if action == "view":
        return {
            "opened": True, "scope": "仅此 Bot 的 Telegram 我的空间",
            "how_to_login": "本人私聊发送 /网页登录，使用一次性码，不使用 QQ 密码。",
        }
    return {
        "active_sessions": web.logins.active_count(scope),
        "login_alert": webui_devices.ALERT_MODE_LABELS[_preferences(scope)],
        "scope": "此 Bot 的我的空间网页会话数，不是 Telegram 设备数。",
        "if_suspicious": "请本人私聊发送 /网页登录 下线，再引用预览确认。",
    }


def _valid_preview(bot: Bot, event: PrivateMessageEvent) -> int:
    quote = event.reply_to_message
    if (
        isinstance(quote, PrivateMessageEvent)
        and quote.chat.id == event.chat.id
        and quote.from_.is_bot and str(quote.from_.id) == bot.self_id
        and _original(quote) and getattr(quote, "edit_date", None) is None
        and quote.original_message.extract_plain_text() == web.EXIT_PREVIEW
        and 0 < quote.message_id < event.message_id
    ):
        return quote.message_id
    return 0


def command(  # noqa: PLR0911 - explicit private account verbs
    bot: Bot, event: PrivateMessageEvent, scope: TelegramTextHistoryKey, action: str,
) -> str:
    """Run after live enrollment recheck, with no model-provided identity or args."""
    from .telegram_private_pilot_bootstrap import telegram_private_profile_root

    if action in _STATUS:
        view = account_view(scope, "sessions")
        return (
            f"此 Bot 的「我的空间」在线网页会话：{view['active_sessions']}。"
            f"登录提醒：{view['login_alert']}。不记录设备或地点。\\n"
            "可用 /网页登录 提醒 每次、/网页登录 提醒 关闭、/网页登录 下线。"
        )
    if action in _ALERTS:
        mode = _ALERTS[action]
        root = telegram_private_profile_root(os.environ)
        if root is None:
            return "本 Bot 未开放个人设置，未改变登录提醒。"
        try:
            saved = save_login_alert(root, scope, mode, event.message_id)
        except (OSError, ValueError):
            saved = False
        return (
            f"此 Bot 的网页登录提醒：{webui_devices.ALERT_MODE_LABELS[mode]}。"
            if saved else "设置未保存或这条消息已过期。"
        )
    if action in _EXIT:
        if web.logins.preview_exit(scope, event.message_id):
            return web.EXIT_PREVIEW
        return "此 Bot 没有需要下线的网页会话或登录码。"
    if action == "确认下线":
        if web.logins.confirm_exit(scope, _valid_preview(bot, event)):
            return "此 Bot 的「我的空间」网页登录已下线，未用的登录码也已作废。"
        return "会话已变化或预览无效，请重新发 /网页登录 下线 并回复新预览。"
    return (
        "只支持 /网页登录、/网页登录 设备、"
        "/网页登录 提醒 每次或关闭、/网页登录 下线。"
    )


async def notify_login(
    scope: TelegramTextHistoryKey,
    current: Callable[[TelegramTextHistoryKey], Awaitable[bool]],
) -> None:
    """Best effort after successful sign-in; the cookie/token never leaves the route."""
    if not webui_devices.should_alert({"alertMode": _preferences(scope)}):
        return
    bot = get_bots().get(str(scope.bot_id))
    if not isinstance(bot, Bot) or not isinstance(bot.adapter, Adapter):
        return

    async def allowed() -> bool:
        return (
            await current(scope)
            and get_bots().get(str(scope.bot_id)) is bot
            and _preferences(scope) == "always"
        )

    try:
        await asyncio.wait_for(
            bot.adapter.send_guarded_private_text(
                bot, chat_id=int(scope.actor.user.platform_id),
                text=(
                    "此 Bot 的「我的空间」刚刚有网页登录。"
                    "如果不是你，请发 /网页登录 下线。"
                ),
                before_attempt=allowed, confidential=True,
            ),
            timeout=5,
        )
    except (
        TelegramAdapterException, TelegramOutboundAuthorizationError,
        TelegramRateLimitError, ValueError, asyncio.TimeoutError,
    ):
        return
