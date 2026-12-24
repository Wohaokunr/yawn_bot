# ruff: noqa: TID252
"""插件的静态装配表。未声明的后台能力不会转交给其他平台。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...platform.identity import Platform
from ..schedule.wake import TELEGRAM_AGENT_SOURCE
from .qq import integration as qq
from .qq import schedule as qq_schedule
from .telegram import integration as telegram
from .telegram.group import schedule as telegram_schedule

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from ...data_models.agent_scheduled_task import AgentScheduledTask
    from ...data_models.bot_group import BotGroup
    from ..schedule.execution import ScheduleRoute


@dataclass(frozen=True, slots=True)
class AgentAdapter:
    platform: Platform
    install: Callable[[], None]
    reminders: Callable[[datetime], Awaitable[None]] | None = None
    offers: Callable[[datetime], Awaitable[None]] | None = None
    schedule_sources: frozenset[str] = frozenset()
    resolve_schedule: (
        Callable[
            [AsyncSession, BotGroup | None, AgentScheduledTask],
            Awaitable[ScheduleRoute | None],
        ]
        | None
    ) = None
    requires_lease: bool = True


ADAPTERS = (
    AgentAdapter(
        Platform.QQ,
        qq.install,
        reminders=qq.reminders,
        offers=qq.offers,
        schedule_sources=frozenset({"agent", "manual", "private", "webui_user"}),
        resolve_schedule=qq_schedule.resolve,
        requires_lease=False,
    ),
    AgentAdapter(
        Platform.TELEGRAM,
        telegram.install,
        reminders=telegram.reminders,
        offers=telegram.offers,
        schedule_sources=frozenset({TELEGRAM_AGENT_SOURCE}),
        resolve_schedule=telegram_schedule.resolve,
    ),
)
