"""Read only counters from the Telegram actor's existing, individually granted ports."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.yawn_agent.context.models import as_beijing
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_NOT_FOUND,
    ERROR_PERMISSION,
    ToolError,
)

from .profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
)

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from .personal import PersonalTools

_QUOTA = re.compile(
    r"(?:请|帮我)?(?:查看|查询)(?:我|本人)的(?:今日|今天)?(?:私聊)?(?:额度|剩余额度)[。？?]?"
)
_CHAT = re.compile(r"(?:请|帮我)?(?:查看|查询)我的(?:临时)?(?:对话|聊天)统计[。？?]?")


def data_action(personal: PersonalTools) -> str:
    if personal.organizer_original:
        if _QUOTA.fullmatch(personal.text):
            return "quota"
        if _CHAT.fullmatch(personal.text):
            return "chat"
    return "summary"


def _task_usage(
    personal: PersonalTools, root: Path, now: datetime,
) -> dict[str, int | None]:
    from src.plugins.yawn_core.yawn_agent.private import tasks as private_tasks

    from .background_tasks import (
        _migrate_task_quota,  # pyright: ignore[reportPrivateUsage]
    )

    record = read_telegram_private_record(
        root, personal.key, TelegramPrivateRecord.TASKS,
    )
    if record is None or not isinstance(record.get("flags", {}), dict):
        return {}
    # Migrate the detached read, never write or reserve a new task.
    flags = _migrate_task_quota(record, now=now)
    used = flags.get("task_used", 0) if (
        flags.get("task_day") == as_beijing(now).date().isoformat()
    ) else 0
    if type(used) is not int or used < 0:
        return {}
    daily = private_tasks._daily_limit(personal.key.actor.storage_user_id)
    return {"helper_tasks_left": max(daily - used, 0) if daily else None}


async def _web_usage(personal: PersonalTools, now: datetime) -> dict[str, int]:
    from src.plugins.yawn_core.yawn_agent.private import (
        services as private_services,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        store as private_store,
    )
    from src.plugins.yawn_core.yawn_agent.web_search import policy as web_search_policy

    from .web_scope import telegram_private_web_scope

    scope = personal.web_scope
    if not scope or not web_search_policy.load_settings().enabled:
        return {}
    if (
        scope != telegram_private_web_scope(
            personal.key, scope.daily, scope.before_call,
        )
        or not await scope.before_call()
        or scope.ledger.resolve() != scope.ledger
    ):
        raise ToolError("此私聊未授权读取联网额度。", code=ERROR_PERMISSION)
    record = await asyncio.to_thread(private_store._load_path, scope.ledger)
    used = private_services._web_used_today(record, now)
    if not await scope.before_call():
        raise ToolError("此私聊联网授权已变更。", code=ERROR_PERMISSION)
    return {"web_searches_left": max(scope.effective_daily() - used, 0)}


async def scoped_quota(personal: PersonalTools, now: datetime) -> dict[str, Any]:
    from src.plugins.yawn_core.yawn_agent.private.computer import telegram_inbox_scope
    from src.plugins.yawn_core.yawn_agent.sandbox.policy import (
        load_settings,
        private_usage_for_scope,
    )

    amounts: dict[str, Any] = {}
    if root := personal.tasks_root():
        amounts.update(await asyncio.to_thread(_task_usage, personal, root, now))
    amounts.update(await _web_usage(personal, now))
    if (
        personal.may_execute
        and await personal.may_execute()
        and (settings := load_settings()).enabled and settings.private_enabled
    ):
        scope = telegram_inbox_scope(personal.key)
        usage = await asyncio.to_thread(private_usage_for_scope, scope)
        if not await personal.may_execute() or settings != load_settings():
            raise ToolError("本人的虚拟电脑授权已变更。", code=ERROR_PERMISSION)
        amounts["computer_runs_left"] = usage["left"]
    if root is not None and personal.tasks_root() != root:
        raise ToolError("本人的后台任务授权已变更。", code=ERROR_PERMISSION)
    if "web_searches_left" in amounts and (
        personal.web_scope is None or not await personal.web_scope.before_call()
    ):
        raise ToolError("此私聊联网授权已变更。", code=ERROR_PERMISSION)
    if not amounts:
        raise ToolError("暂无可核实的本人用量记录。", code=ERROR_NOT_FOUND)
    return {
        "scope": "仅当前 Bot 已授权并可核实的个人额度，不代表服务可用性或全局配额。",
        **amounts,
    }
