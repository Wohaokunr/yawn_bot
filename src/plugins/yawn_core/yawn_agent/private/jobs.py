# ruff: noqa: TID252
"""共用定时器。各平台独立检查授权，一处异常不影响其他平台。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot import get_driver, logger
from nonebot_plugin_apscheduler import scheduler

from ...private_chat_bridge import private_agent_config
from ..adapters.registry import ADAPTERS
from ..context.models import now_beijing

if TYPE_CHECKING:
    from typing import Literal


async def _run(job: Literal["reminders", "offers"]) -> None:
    for adapter in ADAPTERS:
        callback = adapter.reminders if job == "reminders" else adapter.offers
        if callback is not None:
            try:
                await callback(now_beijing())
            except Exception:  # noqa: BLE001 - 隔离平台故障
                logger.exception("{} 私聊调度 {} 失败", adapter.platform.value, job)


async def reminder_tick() -> None:
    if private_agent_config.private_agent_enabled:
        await _run("reminders")


async def offer_tick() -> None:
    await _run("offers")


@get_driver().on_startup
async def _register_jobs() -> None:
    for job_id, seconds, callback in (
        ("yawn_private_agent_tick", 20, reminder_tick),
        ("yawn_private_offer_tick", 60, offer_tick),
    ):
        if scheduler.get_job(job_id) is None:
            scheduler.add_job(
                callback,
                "interval",
                seconds=seconds,
                id=job_id,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=seconds,
            )
