"""Telegram 事件注册。私聊输入仍由核心私聊入口检查准入。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.plugins.yawn_core.private_chat_bridge import private_agent_config

if TYPE_CHECKING:
    from datetime import datetime


def install() -> None:
    from .group import dialogue, file_proposals, manage, memory  # noqa: F401
    from .private import offers, relay  # noqa: F401 - 活动监听与转达命令


async def reminders(now: datetime) -> None:
    if private_agent_config.private_agent_proactive:
        from .private.reminders import run_configured_telegram_private_reminders

        await run_configured_telegram_private_reminders(now)


async def offers(now: datetime) -> None:
    from .private.offers import run_configured_telegram_offers

    await run_configured_telegram_offers(now)
