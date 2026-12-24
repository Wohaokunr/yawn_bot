"""Telegram 私聊的守卫发送和投递回执。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import TelegramTextOutbound
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.yawn_agent.private.proactive.decision import SendStatus

    from .history import TelegramTextHistoryKey


async def send_telegram_text(
    bot: Bot,
    scope: TelegramTextHistoryKey,
    text: str,
    before_attempt: Callable[[], Awaitable[bool]],
) -> SendStatus:
    if bot.self_id != str(scope.bot_id):
        return "cancelled"
    try:
        receipt = await TelegramTextOutbound(bot).send_guarded_private_text(
            OutboundText(scope.actor.user, text), before_attempt=before_attempt
        )
    except TelegramOutboundAuthorizationError:
        return "cancelled"
    except (TelegramAdapterException, OSError):
        return "delivery_unknown"
    except ValueError:
        return "failed"
    if (
        isinstance(receipt, str)
        and receipt.isascii()
        and receipt.isdecimal()
        and not receipt.startswith("0")
    ):
        return "sent"
    return "delivery_unknown"
