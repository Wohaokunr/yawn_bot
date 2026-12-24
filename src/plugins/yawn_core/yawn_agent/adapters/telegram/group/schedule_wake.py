# ruff: noqa: TID252
"""Telegram address and delivery port for the original group schedule runner."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from nonebot import get_bots
from nonebot.adapters.telegram import Bot

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.platform.identity import Platform
from src.yawn_telegram_adapter import Adapter

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext

TELEGRAM_GROUP_SCHEDULE_SWITCH = "TELEGRAM_GROUP_AGENT_SCHEDULE_TOOLS"
TELEGRAM_GROUP_SCHEDULE_CONTEXT = "TELEGRAM_GROUP_AGENT_SCHEDULE_CONTEXT"
TELEGRAM_GROUP_SCHEDULE_READ = "TELEGRAM_GROUP_AGENT_SCHEDULE_READ"
TELEGRAM_GROUP_SCHEDULE_FILES = "TELEGRAM_GROUP_AGENT_SCHEDULE_FILES"
GROUP_FILE_KIT = "computer_do"
GROUP_FILE_PREFIX = f"用[{GROUP_FILE_KIT}]"
GROUP_INFO_TOOL = "get_group_info"
GROUP_ADMINS_TOOL = "list_group_admins"
GROUP_MEMBERS_TOOL = "list_group_members"
GROUP_NOTICES_TOOL = "list_group_notices"
WEB_STATUS_TOOL = "web_search_info"
WEB_SEARCH_TOOL = "web_search"
WEB_FETCH_TOOL = "web_fetch"
SCHEDULED_WEB_TOOLS = frozenset({WEB_SEARCH_TOOL, WEB_FETCH_TOOL})
SCHEDULED_GROUP_READ_TOOLS = frozenset({
    GROUP_INFO_TOOL, GROUP_ADMINS_TOOL, GROUP_MEMBERS_TOOL, GROUP_NOTICES_TOOL,
})
SCHEDULED_EXPLICIT_BINDINGS = SCHEDULED_WEB_TOOLS | {
    GROUP_MEMBERS_TOOL, GROUP_NOTICES_TOOL, WEB_STATUS_TOOL,
}
SCHEDULED_READ_TOOLS = SCHEDULED_GROUP_READ_TOOLS | SCHEDULED_EXPLICIT_BINDINGS
NATIVE_READ_GRANT = "_telegram_schedule_read"
NATIVE_READ_FINGERPRINT = "_telegram_schedule_read_fingerprint"


def read_fingerprint(instruction: str) -> str:
    return hashlib.sha256(instruction.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ScheduledReadPlan:
    names: frozenset[str]
    goal: str
    web_grants: tuple[tuple[str, str, str], ...] = ()

    @property
    def grant(self) -> str:
        return ",".join(sorted(self.names))


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("定时工具目标含重复字段。")
    return result


def scheduled_read_plan(  # noqa: PLR0911 - reject malformed grants before execution
    instruction: str,
) -> ScheduledReadPlan | None:
    """Compile only an explicitly persisted, bounded read plan; no model input."""
    head, _, tail = instruction.partition(" ")
    value = tail.strip()
    if not head.startswith("用[") or not head.endswith("]") or not value.isprintable():
        return None
    raw_names = head[2:-1].split(",")
    names = frozenset(raw_names)
    if len(raw_names) != len(names) or not names <= SCHEDULED_READ_TOOLS:
        return None
    network = names & SCHEDULED_WEB_TOOLS
    if not network:
        return ScheduledReadPlan(names, value)
    fields = {
        name: "query" if name == WEB_SEARCH_TOOL else "target"
        for name in sorted(network)
    }
    if len(names) == 1:
        data = {next(iter(fields.values())): value}
        goal = ""
    else:
        try:
            data = json.loads(value, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or data.keys() != {"goal", *fields.values()}:
            return None
        goal = data["goal"]
        if not isinstance(goal, str) or not goal.strip() or not goal.isprintable():
            return None
    grants = []
    for name, field in fields.items():
        target = data[field]
        if (
            not isinstance(target, str) or not target or target != target.strip()
            or scheduled_web_argument(name, target) != field
        ):
            return None
        grants.append((name, field, target))
    return ScheduledReadPlan(names, goal, tuple(grants))


@dataclass(frozen=True, slots=True)
class ScheduledFilePlan:
    source: str
    readers: frozenset[str]

    @property
    def grant(self) -> str:
        return ",".join(sorted({GROUP_FILE_KIT, *self.readers}))


def scheduled_file_plan(instruction: str) -> ScheduledFilePlan | None:
    """Bind one original file kit and optional same-room metadata reads."""
    from ..file_grants import approved_telegram_file_kit

    head, _, value = instruction.partition(" ")
    source = value.strip()
    if not head.startswith("用[") or not head.endswith("]") or not source.isprintable():
        return None
    raw_names = head[2:-1].split(",")
    names = frozenset(raw_names)
    readers = names - {GROUP_FILE_KIT}
    if (
        len(names) != len(raw_names) or GROUP_FILE_KIT not in names
        or not readers <= SCHEDULED_GROUP_READ_TOOLS
    ):
        return None
    try:
        kit = approved_telegram_file_kit(source, allow_excel=True, allow_pdf=True)
    except RecursionError:
        return None
    return ScheduledFilePlan(source, readers) if kit is not None else None


def scheduled_web_argument(tool: str, target: str) -> str | None:
    """Bind one exact public input to the original group web tool schema."""
    from src.plugins.yawn_core.yawn_agent.tools.registry import TOOL_BY_NAME
    from src.plugins.yawn_core.yawn_agent.web_search.client import (
        WebSearchError,
        validate_fetch_url,
    )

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
            and self.bot.adapter is self.adapter
            and self.adapter.allows_group_dialogue(self.bot, self.chat_id)
        )

    def allows_history(self) -> bool:
        # Foreground dialogue history is not permission for an unattended wake.
        return (
            os.getenv(TELEGRAM_GROUP_SCHEDULE_CONTEXT) == "1"
            and self.adapter.allows_group_context(self.bot, self.chat_id)
        )

    def allows_read_tool(
        self, tool: str, group_key: int, *, actor_is_admin: bool = False,
    ) -> bool:
        if os.getenv(TELEGRAM_GROUP_SCHEDULE_READ) != "1" or not self.is_current():
            return False
        if tool == GROUP_NOTICES_TOOL:
            from src.plugins.yawn_core.yawn_agent.group import group_manage

            try:
                return (
                    os.getenv("TELEGRAM_GROUP_MANAGE") == "1"
                    and bool(group_manage.policy_for(group_key, strict=True)["enabled"])
                )
            except (OSError, ValueError):
                return False
        if tool in SCHEDULED_GROUP_READ_TOOLS:
            return os.getenv("TELEGRAM_GROUP_AGENT_READ_TOOLS") == "1"
        if tool in SCHEDULED_WEB_TOOLS or tool == WEB_STATUS_TOOL:
            from src.plugins.yawn_core.yawn_agent.web_search.policy import (
                exposure_reason,
                load_settings,
            )

            return (
                os.getenv("TELEGRAM_GROUP_AGENT_WEB_TOOLS") == "1"
                and exposure_reason(group_key, actor_is_admin=actor_is_admin) is None
                and (tool != WEB_FETCH_TOOL or load_settings().fetch_enabled)
            )
        return False


async def scheduled_file_caption(
    route: TelegramWakeRoute, plan: ScheduledFilePlan,
    context: ToolExecutionContext, current: Callable[[], Awaitable[bool]],
) -> str:
    """Use original same-room readers; publish only bounded summary counts."""
    from nonebot_plugin_orm import get_session

    from .member_list import scoped_member_list_binding
    from .notices import TelegramNotices
    from .reader import telegram_group_reader

    group, actor = context.group_id, context.actor_user_id
    if actor is None or not await current():
        raise PermissionError("当前群查询授权已失效。")
    native = telegram_group_reader(
        route.bot, route.chat_id, group, current, session_factory=get_session,
        admin_list_requested=GROUP_ADMINS_TOOL in plan.readers,
    )
    items: list[str] = []
    if GROUP_INFO_TOOL in plan.readers:
        info = await native.group_info()
        name = " ".join(str(info["group_name"] or "本群").split())[:60]
        items.append(f"{name}：当前成员 {int(info['member_count'])} 人")
    if GROUP_ADMINS_TOOL in plan.readers:
        if native.group_admins is None:
            raise PermissionError("无法读取本群管理员。")
        admins = await native.group_admins()
        items.append(f"已授权的实名管理员：{len(admins)} 人")
    if GROUP_MEMBERS_TOOL in plan.readers:
        roster = await scoped_member_list_binding(
            bot=route.bot, room=route.chat_id, actor=route.creator_id, group_id=group,
            user_id=actor, allowed=current, session_factory=get_session,
        )
        if roster is None:
            raise PermissionError("无法读取本群获准的成员样本。")
        members = await roster.execute({}, context)
        items.append(f"已登记且授权的成员样本：{len(members.result['items'])} 人")
    if GROUP_NOTICES_TOOL in plan.readers:
        notices = TelegramNotices(
            route.bot, route.adapter, route.chat_id, group, after=0, allowed=current,
        )
        result = await notices.read_tool({}, context)
        items.append(f"本 Bot 近期公告：{len(result.result['notices'])} 条")
    if not await current():
        raise PermissionError("当前群查询授权已失效。")
    return "\n".join(items)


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
