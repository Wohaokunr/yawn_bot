"""Telegram address and delivery port for the original group schedule runner."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot import get_bots
from nonebot.adapters.telegram import Bot

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.platform.identity import Platform
from src.yawn_telegram_adapter import Adapter

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.bot_group import BotGroup

TELEGRAM_GROUP_SCHEDULE_SWITCH = "TELEGRAM_GROUP_AGENT_SCHEDULE_TOOLS"
TELEGRAM_GROUP_SCHEDULE_CONTEXT = "TELEGRAM_GROUP_AGENT_SCHEDULE_CONTEXT"
TELEGRAM_GROUP_SCHEDULE_READ = "TELEGRAM_GROUP_AGENT_SCHEDULE_READ"
TELEGRAM_GROUP_SCHEDULE_FILES = "TELEGRAM_GROUP_AGENT_SCHEDULE_FILES"
GROUP_FILE_KIT = "computer_do"
GROUP_FILE_PREFIX = f"用[{GROUP_FILE_KIT}]"
GROUP_INFO_TOOL = "get_group_info"
GROUP_ADMINS_TOOL = "list_group_admins"
WEB_SEARCH_TOOL = "web_search"
WEB_FETCH_TOOL = "web_fetch"
SCHEDULED_WEB_TOOLS = frozenset({WEB_SEARCH_TOOL, WEB_FETCH_TOOL})
SCHEDULED_GROUP_READ_TOOLS = frozenset({GROUP_INFO_TOOL, GROUP_ADMINS_TOOL})
SCHEDULED_READ_TOOLS = SCHEDULED_GROUP_READ_TOOLS | SCHEDULED_WEB_TOOLS
NATIVE_READ_GRANT = "_telegram_schedule_read"


def scheduled_read_request(instruction: str) -> tuple[str, str] | None:
    """Parse an explicit, persisted task declaration, never model-supplied input."""
    work, _, value = instruction.partition(" ")
    tool = work.removeprefix("用[").removesuffix("]")
    if work != f"用[{tool}]" or tool not in SCHEDULED_READ_TOOLS:
        return None
    return tool, value.strip()


def scheduled_web_argument(tool: str, target: str) -> str | None:
    """Bind one exact public input to the original group web tool schema."""
    from .tool_registry import TOOL_BY_NAME
    from .web_search_client import WebSearchError, validate_fetch_url

    if tool not in SCHEDULED_WEB_TOOLS or not target.isprintable():
        return None
    field = "target" if tool == WEB_FETCH_TOOL else "query"
    if len(target) > TOOL_BY_NAME[tool].properties[field]["maxLength"]:
        return None
    if tool == WEB_FETCH_TOOL:
        try:
            if any(c.isspace() for c in target) or validate_fetch_url(target) != target:
                return None
        except (WebSearchError, ValueError):
            return None
    return field


def _telegram_id(row: BotUser | BotGroup | None, *, group: bool = False) -> int | None:
    if row is None or row.platform != Platform.TELEGRAM.value:
        return None
    try:
        value = int(row.platform_id)
    except (TypeError, ValueError):
        return None
    valid_sign = value < 0 if group else value > 0
    return value if str(value) == row.platform_id and valid_sign else None


@dataclass(frozen=True, slots=True)
class TelegramWakeRoute:
    bot: Bot
    adapter: Adapter
    chat_id: int
    creator_id: int

    def is_current(self) -> bool:
        return (
            os.getenv(TELEGRAM_GROUP_SCHEDULE_SWITCH) == "1"
            and get_bots().get(self.bot.self_id) is self.bot
            and self.adapter.current_group_agent_target(self.bot) == self.chat_id
        )

    def allows_history(self) -> bool:
        # Foreground dialogue history is not permission for an unattended wake.
        return (
            os.getenv(TELEGRAM_GROUP_SCHEDULE_CONTEXT) == "1"
            and self.adapter.allows_group_context(self.bot, self.chat_id)
        )

    def allows_read_tool(self, tool: str, group_key: int) -> bool:
        if os.getenv(TELEGRAM_GROUP_SCHEDULE_READ) != "1" or not self.is_current():
            return False
        if tool in SCHEDULED_GROUP_READ_TOOLS:
            return os.getenv("TELEGRAM_GROUP_AGENT_READ_TOOLS") == "1"
        if tool in SCHEDULED_WEB_TOOLS:
            from .web_search_policy import exposure_reason, load_settings

            return (
                os.getenv("TELEGRAM_GROUP_AGENT_WEB_TOOLS") == "1"
                and exposure_reason(group_key, actor_is_admin=False) is None
                and (tool != WEB_FETCH_TOOL or load_settings().fetch_enabled)
            )
        return False


async def resolve_group_wake_route(
    session: AsyncSession,
    group: BotGroup | None,
    bot_id: int | None,
    creator_id: int,
) -> TelegramWakeRoute | None:
    """Look up exact saved platform identities; never select a fallback bot."""
    chat = _telegram_id(group, group=True)
    if chat is None or bot_id is None:
        return None
    target = _telegram_id(await session.get(BotUser, bot_id))
    creator = _telegram_id(await session.get(BotUser, creator_id))
    if target is None or creator is None or target == creator:
        return None
    bot = get_bots().get(str(target))
    if not isinstance(bot, Bot) or not isinstance(bot.adapter, Adapter):
        return None
    route = TelegramWakeRoute(bot, bot.adapter, chat, creator)
    return route if route.is_current() else None
