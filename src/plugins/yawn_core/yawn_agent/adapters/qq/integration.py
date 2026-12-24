"""QQ Agent 的事件注册和后台任务入口。"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from nonebot import get_driver, logger

from src.plugins.yawn_core.platform.qq_bots import get_qq_bots
from src.plugins.yawn_core.private_chat_bridge import register_private_handler
from src.plugins.yawn_core.yawn_agent.private import tasks
from src.plugins.yawn_core.yawn_agent.private.proactive import reports

from .private_delivery import send_qq

if TYPE_CHECKING:
    from datetime import datetime


def install() -> None:
    from src.plugins.yawn_core.yawn_agent.group import proactive  # noqa: F401 - 群参与
    from src.plugins.yawn_core.yawn_agent.private import agent as private_agent
    from src.plugins.yawn_core.yawn_agent.private import team, turn_taking

    from . import agent, commands  # noqa: F401 - NoneBot 事件与命令注册

    register_private_handler(private_agent.handle_private_turn)
    reports.register_reporter(private_agent.report_task, private_agent.notify_progress)
    turn_taking.register_resume(private_agent.resume_after_wait)
    team.register_coordinator(private_agent.coordinate)
    driver = get_driver()
    driver.on_startup(_recover_private_tasks)
    driver.on_shutdown(tasks.shutdown)


async def _recover_private_tasks() -> None:
    try:
        count = tasks.recover_on_startup()
    except Exception:  # noqa: BLE001
        logger.exception("私聊子任务恢复失败")
        return
    if count:
        logger.info(f"私聊子任务：{count} 个因重启中断，已记为失败")


def _private_bot():
    return next((bot for bot in get_qq_bots().values() if bot is not None), None)


async def reminders(now: datetime) -> None:
    from src.plugins.yawn_core.yawn_agent.private.proactive.scheduler import run_tick
    from src.plugins.yawn_core.yawn_agent.private.proactive.turns import (
        run_scheduled_turn,
    )

    bot = _private_bot()
    if bot is None:
        return

    async def send(user_id: int, text: str) -> bool:
        return await send_qq(bot, user_id, text) == "sent"

    try:
        await run_tick(now, send, wake=partial(run_scheduled_turn, bot))
    finally:
        from src.plugins.yawn_core.yawn_agent.context.models import now_beijing

        await reports.flush_held(now_beijing())


async def offers(now: datetime) -> None:
    from src.plugins.yawn_core.yawn_agent.private.proactive.offers import run_offer_tick

    if (bot := _private_bot()) is not None:
        await run_offer_tick(now, bot)
