"""Deliver an already-authorized reminder without building another scheduler."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from functools import partial
from itertools import combinations, permutations
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from nonebot import get_bots, logger
from nonebot.adapters.telegram import Bot
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.private_chat_bridge import (
    private_agent_config,
    private_turn_lock,
)
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.plugins.yawn_core.yawn_agent.adapters.telegram.file_grants import (
    WORKSPACE_CATALOG_TOOL,
    WORKSPACE_STATUS_TOOL,
    approved_telegram_file_kit,
    confirmed_telegram_docx_ref,
    parse_scoped_computer_grant,
)
from src.plugins.yawn_core.yawn_agent.private import store as private_store
from src.plugins.yawn_core.yawn_agent.private.computer import (
    confirmed_telegram_text_ref,
)
from src.plugins.yawn_core.yawn_agent.private.organizer import (
    add_reminder,
    cancel_reminder_for_record,
    checked_reminder_content,
    edit_reminder_for_record,
    list_reminders_for_record,
    reminder_history_for_record,
    reminder_pause_for_record,
    snooze_reminder_for_record,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.gates import (
    agent_on,
    clock_from,
)
from src.plugins.yawn_core.yawn_agent.private.proactive.scheduler import (
    ScopedWakeDelivery,
    ScopedWakeText,
    run_scoped_private_notifications,
)
from src.plugins.yawn_core.yawn_agent.private.schedule import (
    RESULT_LABELS,
    recent_run_receipts,
)
from src.plugins.yawn_core.yawn_agent.private.schedule_tool import (
    PRIVATE_PREVIEW_PROPERTIES,
    TOOL_PROPERTIES,
)
from src.plugins.yawn_core.yawn_agent.schedule.policy import load_settings
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_DUPLICATE,
    ERROR_INVALID_ARGS,
    ERROR_NOT_FOUND,
    ToolError,
    validate_tool_arguments,
)
from src.plugins.yawn_core.yawn_agent.web_search.policy import (
    load_settings as load_web_settings,
)
from src.yawn_telegram_adapter import Adapter

from .agent_identity import (
    TelegramPrivateAgentIdentity,
    resolve_telegram_private_command_actor,
)
from .artifacts import send_scoped_background_artifact
from .background_tasks import (
    DateTaskInbox,
    run_scheduled_file_worker,
    run_scheduled_text_worker,
)
from .delivery import send_telegram_text
from .history import TelegramTextHistoryKey
from .pilot_bootstrap import (
    _complete,
    _configured_private_root,
    _settings,
    telegram_private_agenda_root,
    telegram_private_profile_root,
    telegram_private_task_root,
    telegram_private_web_daily,
)
from .profile import (
    TelegramPrivateRecord,
    read_telegram_private_record,
    update_telegram_reminder_record,
)
from .task_policy import explicit_worker_directory
from .text_turn import run_telegram_scheduled_turn
from .web_scope import telegram_private_web_scope
from .worker_tools import (
    NOTES_TOOL,
    PERSONAL_READS,
    PERSONAL_WORKER_GRANTS,
    TODO_TOOL,
    WEB_FETCH_TOOL,
    WEB_SEARCH_TOOL,
    WEB_WORKER_GRANTS,
    WORKER_WEB_TOOLS,
    directory_grant,
    parse_scoped_web_grant,
    valid_worker_notes_keyword,
    worker_web_targets,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from pathlib import Path

    from src.plugins.yawn_core.yawn_agent.private.proactive.scheduler import (
        _FiringGate,
        _ScopedSend,
    )
    from src.plugins.yawn_core.yawn_agent.private.schedule import Firing

    from .pilot_gate import TelegramPrivatePilotEnrollment
    from .text_turn import TelegramCompletion


async def dispatch_telegram_private_reminders(  # noqa: PLR0913 - bound transport
    root: Path,
    scope: TelegramTextHistoryKey,
    bot: Bot,
    now: datetime,
    still_enrolled: Callable[[], Awaitable[bool]],
    *,
    complete: TelegramCompletion | None = None,
    tasks_root: Callable[[], Path | None] | None = None,
    agenda_root: Callable[[], Path | None] | None = None,
    notes_root: Callable[[], Path | None] | None = None,
    web_daily: Callable[[], int] = lambda: 0,
    workspace_enabled: Callable[[], bool] = lambda: False,
    computer_enabled: Callable[[], bool] = lambda: False,
) -> int:
    """Run one known Bot/native/canonical scope; never looks up other accounts."""
    if bot.self_id != str(scope.bot_id):
        return 0

    async def send(
        text: str, current: Callable[[], Awaitable[bool]]
    ) -> bool:
        return await send_telegram_text(bot, scope, text, current) == "sent"

    async def wake(
        firing: Firing,
        snapshot: Mapping[str, Any],
        current: Callable[[], Awaitable[bool]],
    ) -> str | ScopedWakeText | ScopedWakeDelivery | None:
        tools = _recorded_worker_tools(snapshot.get("telegram_worker_tools", []))

        async def enabled_and_current() -> bool:
            return _scheduled_agent_enabled() and await current()

        if snapshot.get("telegram_worker") is True and tools == (_WORKER_KIT_TOOL,):
            return await _wake_file_kit(
                bot, scope, firing, now, enabled_and_current,
                tasks_root=tasks_root,
                computer_enabled=lambda: workspace_enabled() and computer_enabled(),
            )
        if complete is None or not _scheduled_agent_enabled():
            return None
        if snapshot.get("telegram_worker") is True:
            return await _wake_telegram_worker(
                scope, firing, now, complete=complete, current=enabled_and_current,
                recorded_tools=snapshot.get("telegram_worker_tools", []),
                directory=snapshot.get("telegram_worker_directory"),
                tasks_root=tasks_root, agenda_root=agenda_root, web_daily=web_daily,
                notes_root=notes_root,
                workspace_enabled=workspace_enabled, computer_enabled=computer_enabled,
            )

        text = await run_telegram_scheduled_turn(
            scope, firing, now=now.replace(tzinfo=_BEIJING),
            complete=complete, current=enabled_and_current,
            use_toolbox=snapshot.get("telegram_toolbox") is True,
        )
        if not text or not await enabled_and_current():
            return None
        return ScopedWakeText(text, enabled_and_current)

    return await run_scoped_private_notifications(
        partial(update_telegram_reminder_record, root, scope),
        now,
        still_enrolled,
        send,
        read=partial(
            read_telegram_private_record, root, scope, TelegramPrivateRecord.REMINDERS
        ),
        wake_text=wake,
        agent_turn=partial(private_turn_lock, scope),
    )


async def _wake_file_kit(  # noqa: PLR0913 - bound reminder and workspace
    bot: Bot, scope: TelegramTextHistoryKey, firing: Firing, now: datetime,
    current: _FiringGate, *,
    tasks_root: Callable[[], Path | None] | None,
    computer_enabled: Callable[[], bool],
) -> ScopedWakeDelivery:
    worker_root = tasks_root() if tasks_root else None

    async def allowed() -> bool:
        return (
            worker_root is not None and tasks_root is not None
            and tasks_root() == worker_root and computer_enabled() and await current()
        )

    artifact = None
    if worker_root is not None and await allowed():
        inbox = DateTaskInbox(
            worker_root, scope, 0, "", now, allowed,
            workspace_allowed=allowed, computer_allowed=allowed,
        )
        artifact = await run_scheduled_file_worker(inbox, firing.content)

    async def deliver(still_due: _FiringGate, send: _ScopedSend) -> tuple[bool, str]:
        if artifact is not None:
            receipt = await send_scoped_background_artifact(
                bot, scope, artifact, before_attempt=allowed,
            )
            if receipt.status == "confirmed":
                return True, "done"
            if receipt.status == "unknown":
                # Delivery may already have succeeded. Do not replay the upload.
                return False, "unconfirmed"
        fallback = await send("这次定时文件任务未能交付附件。", still_due)
        return fallback, "fallback" if fallback else "unconfirmed"

    return ScopedWakeDelivery(deliver)


async def _wake_telegram_worker(  # noqa: C901, PLR0911, PLR0913 - scoped capabilities
    scope: TelegramTextHistoryKey,
    firing: Firing,
    now: datetime,
    *,
    complete: TelegramCompletion,
    current: Callable[[], Awaitable[bool]],
    recorded_tools: Any,
    directory: object,
    tasks_root: Callable[[], Path | None] | None,
    agenda_root: Callable[[], Path | None] | None,
    notes_root: Callable[[], Path | None] | None,
    web_daily: Callable[[], int],
    workspace_enabled: Callable[[], bool],
    computer_enabled: Callable[[], bool],
) -> str | ScopedWakeText | None:
    worker_root = tasks_root() if tasks_root is not None else None
    tools = _recorded_worker_tools(recorded_tools)
    if worker_root is None or tools is None:
        return None
    wants_directory = tools == (_WORKER_DIRECTORY_GRANT,)
    if wants_directory:
        if not isinstance(directory, str) or directory_grant(directory) != directory:
            return None
    elif directory is not None:
        # A stored path on an old/different grant is never authorization to list it.
        return None
    wants_docx = _WORKER_DOCX_TOOL in tools
    wants_file = wants_docx or _WORKER_FILE_TOOL in tools
    resolve_file = (
        confirmed_telegram_docx_ref if wants_docx else confirmed_telegram_text_ref
    )
    needs_workspace = wants_file or wants_directory or bool(
        {_WORKER_STATUS_GRANT, WORKSPACE_CATALOG_TOOL}.intersection(tools)
    )
    if (needs_workspace and not workspace_enabled()) or (
        wants_file and not resolve_file(firing.content)
    ) or (wants_docx and not computer_enabled()):
        return None
    web_tool = WEB_FETCH_TOOL if WEB_FETCH_TOOL in tools else next(
        (name for name in tools if name in WORKER_WEB_TOOLS), ""
    )
    web_limit = web_daily() if web_tool else 0
    if web_tool and (
        web_limit <= 0 or not _worker_web_enabled(web_tool)
        or not worker_web_targets(tools, firing.content)
    ):
        return None
    wants_notes = NOTES_TOOL in tools
    approved_notes = notes_root() if wants_notes and notes_root is not None else None
    if wants_notes and approved_notes is None:
        return None
    wants_todos = TODO_TOOL in tools
    todo_root = agenda_root() if wants_todos and agenda_root is not None else None
    if wants_todos and todo_root is None:
        return None

    async def worker_current() -> bool:
        if not await current():
            return False
        if tasks_root is None or tasks_root() != worker_root:
            return False
        if (needs_workspace and not workspace_enabled()) or (
            wants_docx and not computer_enabled()
        ):
            return False
        if web_tool and (web_daily() != web_limit or not _worker_web_enabled(web_tool)):
            return False
        if wants_notes and (notes_root is None or notes_root() != approved_notes):
            return False
        return not wants_todos or (
            agenda_root is not None and agenda_root() == todo_root
        )

    inbox = DateTaskInbox(
        worker_root, scope, 0, "", now, worker_current, complete=complete,
        agenda_root=todo_root,
        notes_root=notes_root,
        workspace_allowed=worker_current if needs_workspace else None,
        computer_allowed=worker_current if wants_docx else None,
        web_scope=telegram_private_web_scope(scope, web_limit, worker_current),
    )
    worker_tools = tuple(
        WORKSPACE_STATUS_TOOL if name in {_WORKER_STATUS_GRANT, _WORKER_DIRECTORY_GRANT}
        else name
        for name in tools if name not in {_WORKER_FILE_TOOL, _WORKER_DOCX_TOOL}
    )
    text = await run_scheduled_text_worker(
        inbox, title=firing.title or "文字任务", goal=firing.content,
        toolsets=worker_tools,
        file_ref=firing.content if wants_file else None, docx=wants_docx,
        directory=directory if isinstance(directory, str) else None,
    )
    if not text or not await worker_current():
        return None
    return ScopedWakeText(text, worker_current)


_REMINDERS = "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS"
_ROOT = "YAWN_TELEGRAM_PRIVATE_PILOT_REMINDERS_ROOT"


_REMINDER_COMMANDS = frozenset({"/定时提醒", "/提醒"})
_REMINDER_TIME = re.compile(
    r"(一次|每天|工作日|每周|每月) +"
    r"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2})"
)
# One approved mapping for creation, persisted scope validation, and display.
_WORKER_FILE_TOOL = "computer_files"
_WORKER_DOCX_TOOL = "computer_docx"
_WORKER_KIT_TOOL = "computer_do"
_WORKER_STATUS_GRANT = "computer_status"
_WORKER_DIRECTORY_GRANT = "computer_directory"
_CONFIRM_DIRECTORY = "确认目录委派"
_LOCAL_SCHEDULE_GRANTS = (
    "toolbox", "schedules", _WORKER_STATUS_GRANT, WORKSPACE_CATALOG_TOOL,
)
_WORKER_ACTION_TOOLS = {
    # Every explicit subset of these local, read-only operations is permitted.
    # Alternate ordering stores the same tuple; unrelated grants never combine.
    **{
        f"到点委派[{','.join(order)}]": grant
        for count in range(1, len(_LOCAL_SCHEDULE_GRANTS) + 1)
        for grant in combinations(_LOCAL_SCHEDULE_GRANTS, count)
        for order in permutations(grant)
    },
    "到点委派": (),

    _CONFIRM_DIRECTORY: (_WORKER_DIRECTORY_GRANT,),
    "到点委派[web_search]": (WEB_SEARCH_TOOL,),
    "到点委派[web_fetch]": (WEB_FETCH_TOOL,),
    "到点委派[computer_files]": (_WORKER_FILE_TOOL,),
    "到点委派[computer_docx]": (_WORKER_DOCX_TOOL,),
    "到点委派[computer_do]": (_WORKER_KIT_TOOL,),
    **{
        f"到点委派[{','.join(order)}]": (file_tool, "toolbox")
        for file_tool in (_WORKER_FILE_TOOL, _WORKER_DOCX_TOOL)
        for order in permutations((file_tool, "toolbox"))
    },
    **{
        f"到点委派[{','.join(order)}]": grant
        for grant in sorted(PERSONAL_WORKER_GRANTS | WEB_WORKER_GRANTS)
        for order in permutations(grant)
    },
}
_WORKER_GRANTS = frozenset(_WORKER_ACTION_TOOLS.values())
_WORKER_LABELS = {
    NOTES_TOOL: "只读本人笔记",
    TODO_TOOL: "只读待办", "toolbox": "小工具箱", WEB_SEARCH_TOOL: "搜索",
    WEB_FETCH_TOOL: "只读指定公开网页", _WORKER_FILE_TOOL: "只读指定附件",
    _WORKER_KIT_TOOL: "原虚拟电脑处理附件",
    _WORKER_DOCX_TOOL: "只读指定 Word",
    "schedules": "定时时间预览",
    _WORKER_STATUS_GRANT: "工作区可用状态",
    _WORKER_DIRECTORY_GRANT: "只列已确认目录",
    WORKSPACE_CATALOG_TOOL: "可委派的电脑能力目录",
}
_WORKER_FIXED_TARGETS = {
    NOTES_TOOL: "笔记关键词",
    WEB_SEARCH_TOOL: "搜索词",
    WEB_FETCH_TOOL: "公开网址",
    _WORKER_FILE_TOOL: "附件",
    _WORKER_DOCX_TOOL: "Word 附件",
    _WORKER_KIT_TOOL: "文件能力或参数",
    _WORKER_DIRECTORY_GRANT: "目录",
}
_WORKER_FIXED_REPLIES = {
    (NOTES_TOOL,): "仅按已确认关键词搜索本人笔记，不联网、不改笔记。",
    (_WORKER_DIRECTORY_GRANT,): (
        "到点只让原 QQ 工具列本人确认目录下最多 20 项文件名和大小。"
        "不读正文，只回复本人。"
    ),
    (_WORKER_KIT_TOOL,): "仅处理指定附件，不联网，生成的附件只发回本人私聊。",
    ("schedules",): "只预览时间规则，不创建提醒、不联网，只回复本人。",
    (_WORKER_STATUS_GRANT,): "仅检查工作区是否可用，不列出或读取文件，只回复本人。",
    (WORKSPACE_CATALOG_TOOL,): "只列出可委派的离线电脑能力，不执行或读文件。",
    (WEB_SEARCH_TOOL,): "每次只按所填关键词搜索一次，不开网页，只回复本人。",
    (WEB_FETCH_TOOL,): "每次只读所填公开网址首段，不打开其它链接，只回复本人。",
    ("toolbox", "schedules"): (
        "只开放小工具箱和时间预览，不创建提醒、不联网、不读文件。"
    ),
}
_WEB_GRANT_ACTION = "到点委派[web]"
_COMPUTER_GRANT_ACTION = "到点委派[computer]"
_WORKER_ACTIONS = "|".join(
    re.escape(name) for name in (
        *_WORKER_ACTION_TOOLS, _WEB_GRANT_ACTION, _COMPUTER_GRANT_ACTION,
    )
)
_REMINDER_FORMAT = re.compile(
    rf"(创建|到点摘要|到点用小工具箱|{_WORKER_ACTIONS})"
    r"\s+([^|]+)\|([^|]+)\|([^|]+)"
)


def _recorded_worker_tools(value: Any) -> tuple[str, ...] | None:
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        return None
    tools = tuple(value)
    return tools if tools in _WORKER_GRANTS else None


_REMINDER_HELP = (
    "用法：/提醒 创建 名称 | 一次 2099-01-02 08:00 | 提醒内容（北京时间）；"
    "也可换成「每天」「工作日」「每周」或「每月」（短月没有对应日期则跳过）。"
    "本人笔记和待办可合用："
    "/提醒 到点委派[notes,todos] 复盘 | 每天 2099-01-02 08:00 | 棋谱。"
    "含 notes 时最后一栏只填固定关键词。"
    "用 /提醒 列表查看，或用 /提醒 暂停、恢复、取消后跟编号。"
    "改时间：/提醒 改期 1 | 每天 2099-01-03 08:00。"
    "改内容：/提醒 改内容 1 | 新内容（不改时间或授权）。"
    "只延后本次：/提醒 延后 1 15；查看近期运行记录：/提醒 历史 1。"
    "可用原 QQ 字段一次改定时 Agent 的标题、原文和时间："
    '/提醒 Agent {"action":"edit","ref":"p1",'
    '"title":"新标题","in_minutes":30}。'
    '创建或改期也可使用 QQ 规则，例如 {"kind":"interval","every_minutes":60}。'
    "只整理所附原文：/提醒 到点摘要 名称 | 一次 2099-01-02 08:00 | 原文。"
    "到点做一次换算等：/提醒 到点用小工具箱 名称 | 一次 2099-01-02 08:00 | 要做的事。"
    "到点委派文字任务：/提醒 到点委派 名称 | 一次 2099-01-02 08:00 | 文字任务。"
    "给这次委派开放小工具箱时，用「到点委派[toolbox]」。"
    'QQ 的「到点委派[web]」须填一个 JSON 搜索词 {"query":"关键词"}'
    '或网址 {"target":"公开网址"}。'
    "只预览时间规则时，用「到点委派[schedules]」。"
    "小工具箱、时间预览和工作区状态可按需同时授权，用逗号分隔。"
    "只查工作区是否可用时，用「到点委派[computer_status]」。"
    '「到点委派[computer]」可填写 {"action":"info"}、{"action":"list"}，'
    '指定 {"action":"list","prefix":"out/报告/"} 则先预览，发确认命令才安排目录清单。'
    "也可指定文件转换能力和参数。"
    "只摘要一份 Word 附件时，用「到点委派[computer_docx]」并填写附件路径。"
    "需要同时计算，可明确加 toolbox，例如「到点委派[computer_docx,toolbox]」。"
    "只读本人的未完成待办，用「到点委派[todos]」。"
    "待办可明确组合小工具箱和时间预览，例如「到点委派[todos,schedules]」。"
    "只按固定关键词搜索：/提醒 到点委派[web_search] 名称"
    " | 一次 2099-01-02 08:00 | 关键词。"
    "只读固定公开网页：/提醒 到点委派[web_fetch] 摘要"
    " | 一次 2099-01-02 08:00 | https://example.com/notes。"
    "只读本人指定的文件：/提醒 到点委派[computer_files] 摘要"
    " | 一次 2099-01-02 08:00 | sandbox:inbox/example.txt。"
    "用原电脑到点处理 CSV 并回传：/提醒 到点委派[computer_do] 报表"
    ' | 一次 2099-01-02 08:00 | {"capability":"doc.csv_to_xlsx",'
    '"args":{"path":"sandbox:inbox/example.csv"}}。'
)
_REPEATS = {"一次": "none", "每天": "daily", "工作日": "weekdays", "每周": "weekly"}
_MAX_RECENT_REQUESTS = 64
_MAX_LIST_ITEMS = 12
_REMINDER_ACTION = re.compile(r"(取消|暂停|恢复|历史) +([1-9][0-9]{0,11})")
_REMINDER_CONTENT_EDIT = re.compile(r"改内容 +([1-9][0-9]{0,11})\s*\|([^|]+)")
_REMINDER_RESCHEDULE = re.compile(r"改期 +([1-9][0-9]{0,11})\s*\|([^|]+)")
_RULE_PROPERTIES = {
    key: value for key, value in PRIVATE_PREVIEW_PROPERTIES.items()
    if key not in {"action", "in_minutes"}
}
_MAX_RULE_CHARS = 1500
_REMINDER_SNOOZE = re.compile(r"延后 +([1-9][0-9]{0,11}) +([1-9][0-9]{0,3})")
_AGENT_DRAFT_REQUEST = re.compile(
    r"^(?:请|帮我)?(?:拟(?:一条|一个)?|管理)(?:私聊)?定时 Agent\s*[:：]\s*\S",
    re.IGNORECASE,
)
_AGENT_ACTIONS = ("list", "add", "edit", "pause", "resume", "cancel", "history")
_AGENT_FIELDS = {
    **{key: PRIVATE_PREVIEW_PROPERTIES[key] for key in _RULE_PROPERTIES},
    "in_minutes": PRIVATE_PREVIEW_PROPERTIES["in_minutes"],
    "action": {**TOOL_PROPERTIES["action"], "enum": list(_AGENT_ACTIONS)},
    "ref": {"type": "string", "pattern": r"^p[1-9][0-9]{0,10}$"},
    "title": {**TOOL_PROPERTIES["title"], "minLength": 1},
    "content": {**TOOL_PROPERTIES["content"], "maxLength": 300},
}
_MAX_SNOOZE_MINUTES = 1440
_MAX_TITLE = 40
_MAX_CONTENT = 120
_BEIJING = ZoneInfo("Asia/Shanghai")


def is_reminder_command(text: str) -> bool:
    words = text.split(maxsplit=1)
    return bool(words and words[0] in _REMINDER_COMMANDS)


def reminder_root(environ: Mapping[str, str]) -> Path | None:
    if (
        environ.get(_REMINDERS) != "1"
        or not private_agent_config.private_agent_proactive
        or not _settings(environ).outbound_enabled
    ):
        return None
    return _configured_private_root(environ, _ROOT)


def _scheduled_agent_label(item: Mapping[str, Any]) -> str:
    if item.get("mode") != "agent":
        return ""
    if item.get("telegram_worker") is True:
        tools = _recorded_worker_tools(item.get("telegram_worker_tools", []))
        if tools is None:
            return "〔到点委派·授权无效〕"
        labels = "·".join(_WORKER_LABELS[name] for name in tools)
        return f"〔到点委派·{labels}〕" if labels else "〔到点委派〕"
    if item.get("telegram_toolbox") is True:
        return "〔到点用小工具箱〕"
    return "〔到点摘要〕"


def list_telegram_private_reminders(
    root: Path, scope: TelegramTextHistoryKey, *, agents_only: bool = False,
) -> str:
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.REMINDERS)
    if record is None or not isinstance(record.get("reminders"), list):
        return "没有可读取的私聊提醒。"
    if agents_only:
        record = {
            **record,
            "reminders": [
                item for item in record["reminders"] if item.get("mode") == "agent"
            ],
        }
    listing = list_reminders_for_record(record)
    if not listing["total"]:
        return "没有待发的私聊提醒。"
    title = "定时 Agent" if agents_only else "提醒"
    lines = [f"你的私聊{title}（北京时间）："]
    for reminder in listing["reminders"][:_MAX_LIST_ITEMS]:
        raw = private_store.find(record, "reminders", reminder["id"]) or {}
        label = raw.get("title") or reminder["content"]
        state = "（已暂停）" if reminder.get("paused") else ""
        kind = _scheduled_agent_label(raw)
        ref = f"{'p' if agents_only else '#'}{reminder['id']}"
        lines.append(f"{ref} {reminder['due']}　{label}{kind}{state}")
    if listing["total"] > _MAX_LIST_ITEMS:
        lines.append(f"共 {listing['total']} 条，仅显示前 {_MAX_LIST_ITEMS} 条。")
    return "\n".join(lines)


def _telegram_reminder_time(repeat: str, at: str, now: datetime) -> dict[str, Any]:
    if repeat != "每月":
        return {"at": at, "repeat": _REPEATS[repeat]}
    try:
        first = datetime.fromisoformat(at)
    except ValueError as exc:
        raise ToolError("提醒日期或时间无效。", code=ERROR_INVALID_ARGS) from exc
    if first <= now:
        raise ToolError("提醒时间已经过了。", code=ERROR_INVALID_ARGS)
    return {
        "kind": "monthly",
        "times": [first.strftime("%H:%M")],
        "month_days": [first.day],
        "start_at": at,
    }


def _reminder_timing(text: str, now: datetime) -> tuple[dict[str, Any], str]:
    if match := _REMINDER_TIME.fullmatch(text):
        repeat, at = match.groups()
        return _telegram_reminder_time(repeat, at, now), repeat
    if not text.startswith("{") or len(text) > _MAX_RULE_CHARS:
        raise ToolError(_REMINDER_HELP, code=ERROR_INVALID_ARGS)
    try:
        rule = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ToolError("时间规则格式无效。", code=ERROR_INVALID_ARGS) from exc
    return validate_tool_arguments("提醒规则", _RULE_PROPERTIES, ("kind",), rule), ""


def _scheduled_agent_enabled() -> bool:
    return (
        private_agent_config.private_agent_enabled
        and private_agent_config.private_agent_auto_reply
        and private_agent_config.private_agent_proactive
        and load_settings().private_agent_mode
    )


def _bind_native_reminder(
    record: dict[str, Any], result: dict[str, Any], action: str, message_id: int,
    directory: str | None = None,
) -> None:
    if result.get("reused"):
        return
    item = private_store.find(record, "reminders", result["scheduled"]["id"])
    if item is None:
        msg = "New reminder missing from the scoped record"
        raise OSError(msg)
    if action == _CONFIRM_DIRECTORY:
        item["telegram_worker_directory"] = directory
    item["telegram_last_change_request"] = message_id
    if action in _WORKER_ACTION_TOOLS:
        item["telegram_worker"] = True
        if tools := _WORKER_ACTION_TOOLS[action]:
            item["telegram_worker_tools"] = list(tools)
    elif action == "到点用小工具箱":
        item["telegram_toolbox"] = True


def _worker_web_enabled(tool: str) -> bool:
    settings = load_web_settings()
    return settings.enabled and (tool != WEB_FETCH_TOOL or settings.fetch_enabled)


def _create_telegram_private_reminder(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0915
    root: Path,
    scope: TelegramTextHistoryKey,
    text: str,
    message_id: int,
    now: datetime,
    *,
    worker_enabled: bool,
    agenda_enabled: bool,
    notes_enabled: bool,
    web_enabled: bool,
    workspace_enabled: bool,
    computer_enabled: bool,
) -> str:
    """Create an explicit private notification with the original QQ rules."""
    tail = text.split(maxsplit=1)[1:]
    match = _REMINDER_FORMAT.fullmatch(tail[0]) if tail else None
    if not match or message_id <= 0 or not text.isprintable():
        return _REMINDER_HELP
    action, title, timing, content = (value.strip() for value in match.groups())
    agent = action != "创建"
    directory = None
    preview_directory = False
    if action in {_COMPUTER_GRANT_ACTION, _CONFIRM_DIRECTORY}:
        if len(content) <= _MAX_RULE_CHARS:
            directory = explicit_worker_directory(content)
        if directory is not None:
            preview_directory = action == _COMPUTER_GRANT_ACTION
            action = _CONFIRM_DIRECTORY
            # QQ's ordinary fallback names the task but not the path or file list.
            content = f"定时目录清单：{title}"
        elif action == _CONFIRM_DIRECTORY:
            return "请明确确认一个 inbox 或 out 下的目录。"
    if not (0 < len(title) <= _MAX_TITLE and 0 < len(content) <= _MAX_CONTENT):
        return _REMINDER_HELP
    if action == _WEB_GRANT_ACTION:
        grant = parse_scoped_web_grant(content)
        if grant is None:
            return "请只指定一个有效的搜索词（query）或公开网址（target）。"
        tool, content = grant
        action = f"到点委派[{tool}]"
    if action == _COMPUTER_GRANT_ACTION:
        selected = parse_scoped_computer_grant(content, allow_pdf=True)
        if selected is None:
            return "请明确指定只读状态或目录，或一个原虚拟电脑文件能力和固定参数。"
        tool, content = selected
        native_tool = _WORKER_STATUS_GRANT if tool == WORKSPACE_STATUS_TOOL else tool
        action = f"到点委派[{native_tool}]"
    if agent and not _scheduled_agent_enabled():
        return "当前未开启定时 Agent。可改用普通提醒。"
    if action in _WORKER_ACTION_TOOLS and not worker_enabled:
        return "当前未开启后台任务，不能到点委派。"
    tools = _WORKER_ACTION_TOOLS.get(action, ())
    if _WORKER_KIT_TOOL in tools and (
        not workspace_enabled or not computer_enabled
        or approved_telegram_file_kit(content, allow_excel=True, allow_pdf=True) is None
    ):
        return "需要获准使用原虚拟电脑，并指定本人收件箱文件与受支持的能力。"
    if _WORKER_DOCX_TOOL in tools and (
        not workspace_enabled or not computer_enabled
        or not confirmed_telegram_docx_ref(content)
    ):
        return "需要获准使用原虚拟电脑，并指定本人收件箱的一份 .docx 文件。"
    if (
        {_WORKER_STATUS_GRANT, WORKSPACE_CATALOG_TOOL, _WORKER_DIRECTORY_GRANT}
        .intersection(tools) and not workspace_enabled
    ):
        return "当前私聊未开启工作区读取，不能安排到点查询电脑。"
    if _WORKER_FILE_TOOL in tools:
        if not workspace_enabled:
            return "当前私聊未开启工作区读取，不能安排到点读附件。"
        if not confirmed_telegram_text_ref(content):
            return "请指定本人收件箱中的一个文本、Markdown 或 CSV/TSV 文件。"
    web_tool = WEB_FETCH_TOOL if WEB_FETCH_TOOL in tools else next(
        (name for name in tools if name in WORKER_WEB_TOOLS), ""
    )
    if web_tool:
        label = "读取公开网页" if web_tool == WEB_FETCH_TOOL else "搜索"
        if not web_enabled or not _worker_web_enabled(web_tool):
            return f"当前私聊未获准联网{label}，未设置提醒。"
        if not worker_web_targets(tools, content):
            if tools in WEB_WORKER_GRANTS:
                return "组合委派须用 JSON 给出每个所选工具对应的 query 或 target。"
            target = "公开网址" if web_tool == WEB_FETCH_TOOL else "搜索关键词"
            return f"{target}无效，未设置提醒。"
    if NOTES_TOOL in tools and (
        not notes_enabled or not valid_worker_notes_keyword(content)
    ):
        return "请开启本人私聊笔记并明确指定一个关键词。"
    if TODO_TOOL in tools and not agenda_enabled:
        return "当前私聊未开启待办，不能安排到点读取。"

    if now.tzinfo is not None:
        now = now.astimezone(_BEIJING).replace(tzinfo=None)

    try:
        rule, repeat = _reminder_timing(timing, now)
        args = {
            **rule, "title": title, "content": content,
            "mode": "agent" if agent else "notify",
        }
        create = partial(
            _create_scoped_reminder, args=args, now=now, message_id=message_id,
            action=action, directory=directory,
        )
        if preview_directory:
            # Validate through the same QQ scheduling operation on a detached record.
            result = create({"next_id": 1, "reminders": []})
            grant = json.dumps(
                {"action": "list", "prefix": directory}, ensure_ascii=False,
                separators=(",", ":"),
            )
            return (
                f"尚未保存：{title}。下次 {result['scheduled']['due']}（北京时间）。"
                f"只把「{directory}」下最多 20 项文件名和大小交给后台模型，不读正文。"
                "如无误，请发送完整命令：\n"
                f"/提醒 {_CONFIRM_DIRECTORY} {title} | {timing} | {grant}"
            )
        result = update_telegram_reminder_record(root, scope, create)
    except (ToolError, OSError, ValueError) as exc:
        return str(exc) if isinstance(exc, ToolError) else "提醒未保存，请稍后再试。"
    reply = _created_reply(result, repeat, action=action)
    if directory and result.get("reused"):
        return reply + "未更新任何目录授权；不同目录请另起任务名。"
    return reply + (f"目录：{directory}" if directory else "")


def _create_scoped_reminder(  # noqa: PLR0913 - one approved record mutation
    record: dict[str, Any], *, args: dict[str, Any], now: datetime,
    message_id: int, action: str, directory: str | None = None,
) -> dict[str, Any]:
    if action == _CONFIRM_DIRECTORY and (
        not isinstance(directory, str) or directory_grant(directory) != directory
    ):
        raise ToolError("需要本人明确确认一个目录。", code=ERROR_INVALID_ARGS)
    recent = record.setdefault("telegram_request_ids", [])
    if message_id in recent:
        msg = "这条消息已经设置过提醒，没有重复添加。"
        raise ToolError(msg, code=ERROR_DUPLICATE)
    result = add_reminder(record, args, now)
    _bind_native_reminder(record, result, action, message_id, directory)
    record["telegram_request_ids"] = [*recent, message_id][-_MAX_RECENT_REQUESTS:]
    return result


def add_telegram_group_reminder(
    root: Path,
    scope: TelegramTextHistoryKey,
    args: dict[str, Any],
    now: datetime,
    source: tuple[int, int],
) -> None:
    """Store a one-shot notification in the caller's authorized private scope."""
    chat_id, message_id = source
    if now.tzinfo is not None:
        now = now.astimezone(_BEIJING).replace(tzinfo=None)

    def save(record: dict[str, Any]) -> None:
        cursors = record.setdefault("telegram_group_request_ids", {})
        if message_id <= cursors.get(str(chat_id), 0):
            msg = "这条群消息已经设置过提醒，没有重复添加。"
            raise ToolError(msg, code=ERROR_DUPLICATE)
        add_reminder(record, {**args, "mode": "notify"}, now)
        cursors[str(chat_id)] = message_id

    update_telegram_reminder_record(root, scope, save)


def _personal_worker_notice(tools: tuple[str, ...]) -> str:
    scope = ""
    if NOTES_TOOL in tools:
        scope += "仅按已确认关键词搜索本人笔记一次，不联网、不改笔记。"
    if TODO_TOOL in tools:
        scope += "到点把本人最多十条未完成的待办交给 Agent，不会修改待办。"
    scope += "只回复本人。"
    extra = "、".join(
        _WORKER_LABELS[tool] for tool in tools if tool not in PERSONAL_READS
    )
    if extra:
        scope += f"另开放{extra}，不联网、不读文件。"
    return scope


def _created_reply(  # noqa: PLR0911 - one response per approved mode
    result: dict[str, Any], repeat: str, *, action: str
) -> str:
    due = result["scheduled"]["due"]
    if result.get("reused"):
        # QQ may reuse a reminder with the same text and schedule. Report
        # what actually exists; never imply a reused notification is an Agent.
        return f"已有同样的提醒：{due}，未修改。"
    if action in _WORKER_ACTION_TOOLS:
        tools = _WORKER_ACTION_TOOLS[action]
        label = f"已安排到点委派：{due}（北京时间）。"
        if not tools:
            return label + "只处理文字任务，不调用外部工具。"
        if _WORKER_FILE_TOOL in tools or _WORKER_DOCX_TOOL in tools:
            kind = "Word 文件" if _WORKER_DOCX_TOOL in tools else "文件"
            extra = "同时开放 QQ 小工具箱计算。" if "toolbox" in tools else ""
            return (
                label + f"每次只读指定{kind}届时的前 4000 字，不联网，只回复本人。"
                + extra
            )
        if reply := _WORKER_FIXED_REPLIES.get(tools):
            return label + reply
        if tools in PERSONAL_WORKER_GRANTS:
            return label + _personal_worker_notice(tools)
        if tools in WEB_WORKER_GRANTS:
            names = "、".join(_WORKER_LABELS[tool] for tool in tools)
            return label + f"仅开放{names}，每个固定联网目标各查一次，只回复本人。"
        capabilities = "、".join(_WORKER_LABELS[tool] for tool in tools)
        return label + f"只开放{capabilities}，不联网、不读文件。"
    if action == "到点用小工具箱":
        return (
            f"已安排到点用小工具箱：{due}（北京时间）。"
            "不联网、不读文件，只回复本人。"
        )
    if action == "到点摘要":
        return f"已安排到点摘要：{due}（北京时间）。只整理本条原文，不联网或调用工具。"
    suffix = f"，{repeat}重复" if repeat and repeat != "一次" else ""
    return f"已设置提醒：{due}（北京时间{suffix}）。"


def _cancel_telegram_private_reminder(
    root: Path, scope: TelegramTextHistoryKey, item_id: int
) -> str:
    try:
        result = update_telegram_reminder_record(
            root,
            scope,
            partial(cancel_reminder_for_record, item_id=item_id, unclaimed_only=True),
        )
    except ToolError as exc:
        return str(exc)
    except (OSError, ValueError):
        return "未能取消提醒，请稍后再试。"
    return f"已取消提醒 #{result['cancelled']}。"


def _guard_reminder_change(
    record: dict[str, Any], item_id: int, message_id: int
) -> dict[str, Any] | None:
    item = private_store.find(record, "reminders", item_id)
    if item is None:
        return None
    if item.get("done"):
        raise ToolError("提醒已开始发送，无法修改。", code=ERROR_INVALID_ARGS)
    if message_id <= item.get("telegram_last_change_request", 0):
        raise ToolError("这条提醒操作已处理或已过时。", code=ERROR_DUPLICATE)
    item["telegram_last_change_request"] = message_id
    return item


def _guard_worker_content_edit(entry: dict[str, Any]) -> None:
    grants = _recorded_worker_tools(entry.get("telegram_worker_tools", [])) or ()
    for name in grants:
        if not (subject := _WORKER_FIXED_TARGETS.get(name)):
            continue
        raise ToolError(
            f"不能直接改已授权的{subject}；请取消后重新安排。",
            code=ERROR_INVALID_ARGS,
        )


def _change_reminder(
    root: Path,
    scope: TelegramTextHistoryKey,
    action: str | tuple[str] | int | dict[str, str],
    source: tuple[int, int],
    now: datetime,
) -> str:
    item_id, message_id = source
    if message_id <= 0:
        return _REMINDER_HELP
    if now.tzinfo is not None:
        now = now.astimezone(_BEIJING).replace(tzinfo=None)

    def change(record: dict[str, Any]) -> dict[str, Any]:
        item = _guard_reminder_change(record, item_id, message_id)
        if isinstance(action, dict):
            entry = item or {}
            _guard_worker_content_edit(entry)
            content = checked_reminder_content(
                action["content"], mode=str(entry.get("mode") or "notify")
            )
            return edit_reminder_for_record(
                record, item_id, {"content": content}, now, preserve_pause=True
            )
        if isinstance(action, int):
            return snooze_reminder_for_record(record, item_id, action, now)
        if isinstance(action, tuple):
            args, _ = _reminder_timing(action[0], now)
            return edit_reminder_for_record(
                record, item_id, args, now, preserve_pause=True
            )
        return reminder_pause_for_record(record, item_id, now, pause=action == "暂停")

    try:
        result = update_telegram_reminder_record(root, scope, change)
    except ToolError as exc:
        return str(exc)
    except (OSError, TypeError, ValueError):
        return "暂时无法修改提醒，请稍后再试。"
    return _reminder_change_reply(action, item_id, result)


def _reminder_change_reply(
    action: str | tuple[str] | int | dict[str, str],
    item_id: int, result: dict[str, Any],
) -> str:
    if isinstance(action, int):
        return f"已延后本次提醒 #{item_id} 至 {result['reminder']['due']}（北京时间）。"
    if isinstance(action, tuple):
        reminder = result["reminder"]
        suffix = "，仍暂停" if reminder.get("paused") else ""
        return f"已改期提醒 #{item_id}：{reminder['due']}（北京时间{suffix}）。"
    if isinstance(action, dict):
        return f"已修改提醒 #{item_id} 的内容；时间和授权不变。"
    if action == "暂停" or result.get("resumed"):
        return f"已{action}提醒 #{item_id}。"
    return "提醒已过期，或没有下一次触发时间，已移除。"


def _reminder_history(
    root: Path, scope: TelegramTextHistoryKey, item_id: int,
    *, agent_only: bool = False,
) -> str:
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.REMINDERS)
    data = record or {"reminders": []}
    label = f"定时 Agent p{item_id}" if agent_only else f"提醒 #{item_id}"
    if agent_only and (
        item := private_store.find(data, "reminders", item_id)
    ) is not None and item.get("mode") != "agent":
        return "找不到这个私聊定时 Agent。"
    try:
        entry = reminder_history_for_record(data, item_id)
    except ToolError as exc:
        # Completed schedules leave the active list but retain original receipts.
        recent = [
            {"at": row["at"], "result": RESULT_LABELS.get(row["result"], "状态未知")}
            for row in recent_run_receipts(
                data, item_id, mode="agent" if agent_only else None,
            )
        ]
        if not recent:
            return "找不到这个私聊定时 Agent。" if agent_only else str(exc)
    else:
        recent = entry["reminder"]["recent_runs"]
    if not recent:
        return f"{label} 暂无运行记录。" if agent_only else f"{label} 暂无发送记录。"
    lines = [f"{label} 最近记录（北京时间）："]
    lines.extend(f"{row['at']}　{row['result']}" for row in recent)
    return "\n".join(lines)


def _reminder_action_reply(
    root: Path, scope: TelegramTextHistoryKey, action: str, source: tuple[int, int],
    now: datetime,
) -> str:
    number, _ = source
    if action == "取消":
        return _cancel_telegram_private_reminder(root, scope, number)
    if action == "历史":
        return _reminder_history(root, scope, number)
    return _change_reminder(root, scope, action, source, now)


def _agent_ref_action(
    record: dict[str, Any], args: dict[str, Any], now: datetime, message_id: int,
) -> dict[str, Any]:
    action = args["action"]
    item_id = int(args["ref"][1:])
    item = private_store.find(record, "reminders", item_id)
    if item is None or item.get("mode") != "agent":
        msg = "找不到这个私聊定时 Agent。"
        raise ToolError(msg, code=ERROR_NOT_FOUND)
    _guard_reminder_change(record, item_id, message_id)
    if action == "cancel":
        return cancel_reminder_for_record(record, item_id, unclaimed_only=True)
    if action in ("pause", "resume"):
        return reminder_pause_for_record(record, item_id, now, pause=action == "pause")
    edits = {key: val for key, val in args.items() if key not in ("action", "ref")}
    if "content" in edits:
        _guard_worker_content_edit(item)
        edits["content"] = checked_reminder_content(edits["content"], mode="agent")
    return edit_reminder_for_record(record, item_id, edits, now, preserve_pause=True)


def _agent_command_action(
    record: dict[str, Any], args: dict[str, Any], now: datetime, message_id: int,
) -> dict[str, Any]:
    if message_id <= 0:
        raise ToolError(_REMINDER_HELP, code=ERROR_INVALID_ARGS)
    if args["action"] == "add":
        return _create_scoped_reminder(
            record, args={**args, "mode": "agent"}, now=now, message_id=message_id,
            action="到点摘要",
        )
    return _agent_ref_action(record, args, now, message_id)


def _checked_agent_command(raw: str) -> dict[str, Any]:
    if len(raw) > _MAX_RULE_CHARS:
        msg = "定时 Agent 参数太长。"
        raise ToolError(msg, code=ERROR_INVALID_ARGS)
    return _checked_agent_args(json.loads(raw))


def _checked_agent_args(raw: dict[str, Any]) -> dict[str, Any]:
    args = validate_tool_arguments("schedules", _AGENT_FIELDS, ("action",), raw)
    action = args["action"]
    if action in ("add", "list"):
        if "ref" in args or (action == "list" and len(args) != 1):
            raise ToolError("列表或新建不能指定编号。", code=ERROR_INVALID_ARGS)
    elif "ref" not in args or (action != "edit" and set(args) != {"action", "ref"}):
        msg = "请只指定本人私聊编号，例如 p1。"
        raise ToolError(msg, code=ERROR_INVALID_ARGS)
    timing_details = set(_RULE_PROPERTIES) - {"max_runs"}
    if action == "edit" and timing_details.intersection(args) and not (
        {"kind", "at", "in_minutes"}.intersection(args)
    ):
        msg = "改时间需提供完整规则：kind、at 或 in_minutes。"
        raise ToolError(msg, code=ERROR_INVALID_ARGS)
    return args


def is_telegram_schedule_draft(text: str) -> bool:
    return bool(_AGENT_DRAFT_REQUEST.match(text.strip()))


def telegram_schedule_draft_properties() -> dict[str, Any]:
    return dict(_AGENT_FIELDS)


def _agent_preview_summary(args: dict[str, Any], result: dict[str, Any]) -> str:
    action = args["action"]
    if action == "cancel":
        return f"取消 {args['ref']}，之后不再触发"
    if action == "pause":
        return f"暂停 {args['ref']}，恢复前不触发"
    if action == "resume" and not result.get("resumed"):
        return f"恢复 {args['ref']}：已过期，原调度器会移除该条任务"
    verbs = {"add": "创建文字 Agent", "edit": "修改", "resume": "恢复"}
    target = f" {args['ref']}" if "ref" in args else ""
    item = result.get("scheduled") or result["reminder"]
    if item.get("paused"):
        timing = f"仍暂停；计划时间 {item['due']}（北京时间）"
    else:
        timing = f"现在确认时预计下次 {item['due']}（北京时间）"
    return f"{verbs[action]}{target}；规则：{item['repeat']}；{timing}"


def preview_telegram_schedule_draft(
    root: Path, scope: TelegramTextHistoryKey,
    raw: dict[str, Any], now: datetime, message_id: int,
) -> str:
    """Read authorized data, or validate a proposed change against a detached record."""
    args = _checked_agent_args(raw)
    action = args["action"]
    if action == "list":
        return list_telegram_private_reminders(root, scope, agents_only=True)
    if action == "history":
        return _reminder_history(root, scope, int(args["ref"][1:]), agent_only=True)
    if action == "add" and not _scheduled_agent_enabled():
        msg = "当前未开启定时 Agent。"
        raise ToolError(msg, code=ERROR_INVALID_ARGS)
    record = read_telegram_private_record(root, scope, TelegramPrivateRecord.REMINDERS)
    local_now = now.astimezone(_BEIJING).replace(tzinfo=None) if now.tzinfo else now
    result = _agent_command_action(
        record if record is not None else {"next_id": 1, "reminders": []},
        args, local_now, message_id,
    )
    if result.get("reused"):
        return "已有相同原文和时间规则的提醒，未新增或变更。"
    raw_command = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    _checked_agent_command(raw_command)
    return (
        f"尚未保存：{_agent_preview_summary(args, result)}。"
        "确认后才生效，不扩大工具权限。若无误，请发送下面这条：\n"
        f"/提醒 Agent {raw_command}"
    )


def _agent_command_reply(args: dict[str, Any], result: dict[str, Any]) -> str:
    action = args["action"]
    if action == "add":
        reply = _created_reply(result, "", action="到点摘要")
        if result.get("reused"):
            return reply
        return f"{reply} 编号 p{result['scheduled']['id']}。"
    ref = args["ref"]
    if action == "edit":
        reminder = result["reminder"]
        suffix = "，仍暂停" if reminder.get("paused") else ""
        return (
            f"已修改定时 Agent {ref}：{reminder['due']}（北京时间{suffix}）；"
            "工具权限不变。"
        )
    if action == "resume" and not result.get("resumed"):
        return str(result["note"])
    verb = {"pause": "暂停", "resume": "恢复", "cancel": "取消"}[action]
    return f"已{verb}定时 Agent {ref}。"


def _handle_agent_command(
    root: Path, scope: TelegramTextHistoryKey, raw: str, message_id: int, now: datetime,
) -> str:
    try:
        args = _checked_agent_command(raw)
        action = args["action"]
        if action == "list":
            return list_telegram_private_reminders(root, scope, agents_only=True)
        if action == "history":
            return _reminder_history(root, scope, int(args["ref"][1:]), agent_only=True)
        if action == "add" and not _scheduled_agent_enabled():
            return "当前未开启定时 Agent。可改用普通提醒。"
        if now.tzinfo is not None:
            now = now.astimezone(_BEIJING).replace(tzinfo=None)
        change = partial(
            _agent_command_action, args=args, now=now, message_id=message_id,
        )
        result = update_telegram_reminder_record(root, scope, change)
    except ToolError as exc:
        return str(exc)
    except (OSError, TypeError, ValueError, RecursionError):
        return "定时 Agent 参数无效或记录暂不可用，没有执行更改。"
    return _agent_command_reply(args, result)


def handle_telegram_private_reminder(  # noqa: PLR0911, PLR0913 - explicit commands
    root: Path, scope: TelegramTextHistoryKey, text: str, message_id: int,
    now: datetime, *, worker_enabled: bool = False, agenda_enabled: bool = False,
    notes_enabled: bool = False,
    web_enabled: bool = False, workspace_enabled: bool = False,
    computer_enabled: bool = False,
) -> str:
    tail = text.split(maxsplit=1)[1:]
    if tail and tail[0].startswith("Agent "):
        raw = tail[0].removeprefix("Agent ")
        return _handle_agent_command(root, scope, raw, message_id, now)
    if tail == ["列表"]:
        return list_telegram_private_reminders(root, scope)
    if tail and (edit := _REMINDER_CONTENT_EDIT.fullmatch(tail[0])) is not None:
        number, content = edit.groups()
        content = content.strip()
        if not 0 < len(content) <= _MAX_CONTENT or not content.isprintable():
            return _REMINDER_HELP
        return _change_reminder(
            root, scope, {"content": content}, (int(number), message_id), now
        )
    if tail and (reschedule := _REMINDER_RESCHEDULE.fullmatch(tail[0])) is not None:
        number, timing = reschedule.groups()
        return _change_reminder(
            root, scope, (timing.strip(),), (int(number), message_id), now
        )
    if tail and (snooze := _REMINDER_SNOOZE.fullmatch(tail[0])) is not None:
        number, minutes = map(int, snooze.groups())
        if minutes > _MAX_SNOOZE_MINUTES:
            return "仅能延后 1 到 1440 分钟。"
        return _change_reminder(root, scope, minutes, (number, message_id), now)
    if tail and (request := _REMINDER_ACTION.fullmatch(tail[0])) is not None:
        action, number = request.groups()
        return _reminder_action_reply(
            root, scope, action, (int(number), message_id), now
        )
    return _create_telegram_private_reminder(
        root, scope, text, message_id, now, worker_enabled=worker_enabled,
        agenda_enabled=agenda_enabled, notes_enabled=notes_enabled,
        web_enabled=web_enabled,
        workspace_enabled=workspace_enabled, computer_enabled=computer_enabled,
    )


async def _permitted(
    scope: TelegramTextHistoryKey, bot: Bot, entry: TelegramPrivatePilotEnrollment
) -> bool:
    settings = _settings(os.environ)
    if (
        os.environ.get(_REMINDERS) != "1"
        or not agent_on()
        or not settings.active
        or not settings.outbound_enabled
        or entry not in (settings.enrollment or ())
        or get_bots().get(entry.bot_id) is not bot
    ):
        return False
    try:
        async with get_session() as session:
            if not await telegram_private_allowed(
                session, scope.bot_id, int(entry.user_id)
            ):
                return False
            user = scope.actor.user
            actor = await resolve_telegram_private_command_actor(
                CommandActor(user, user), session
            )
            return actor == scope.actor
    except SQLAlchemyError:
        return False


async def _configured_greetings(
    scope: TelegramTextHistoryKey, bot: Bot, now: datetime,
    guard: Callable[[], Awaitable[bool]],
) -> int:
    from src.plugins.yawn_core.yawn_agent.private.proactive.greetings import too_soon

    from .greetings import (
        dispatch_telegram_private_greetings,
    )

    root = telegram_private_profile_root(os.environ)
    reminders = reminder_root(os.environ)
    if root is None or reminders is None:
        return 0

    async def current() -> bool:
        if (
            telegram_private_profile_root(os.environ) != root
            or reminder_root(os.environ) != reminders
            or not await guard()
        ):
            return False
        record = read_telegram_private_record(
            reminders, scope, TelegramPrivateRecord.REMINDERS,
        )
        return not record or not too_soon(record, now)

    try:
        return await dispatch_telegram_private_greetings(root, scope, bot, now, current)
    except (OSError, ValueError):
        logger.warning("Telegram 私聊问候记录不可用")
        return 0


async def run_configured_telegram_private_reminders(now: datetime) -> int:
    """Consume only configured scopes from the original private scheduler tick."""
    if os.environ.get(_REMINDERS) != "1" or not agent_on():
        return 0
    clock = clock_from(now)
    settings = _settings(os.environ)
    root = _configured_private_root(os.environ, _ROOT)
    if not settings.active or not settings.outbound_enabled or root is None:
        return 0
    sent = 0
    bots = get_bots()
    for entry in settings.enrollment or ():
        bot = bots.get(entry.bot_id)
        if not isinstance(bot, Bot) or not isinstance(bot.adapter, Adapter):
            continue
        user = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, entry.user_id)
        scope = TelegramTextHistoryKey(
            int(entry.bot_id), TelegramPrivateAgentIdentity(user, entry.storage_user_id)
        )
        guard = partial(_permitted, scope, bot, entry)
        if not await guard():
            continue
        existing = read_telegram_private_record(
            root, scope, TelegramPrivateRecord.REMINDERS
        )
        if existing is not None and existing.get("reminders"):
            try:
                sent += await dispatch_telegram_private_reminders(
                    root, scope, bot, clock(), guard, complete=_complete,
                    tasks_root=partial(telegram_private_task_root, os.environ),
                    agenda_root=partial(telegram_private_agenda_root, os.environ),
                    notes_root=partial(telegram_private_profile_root, os.environ),
                    web_daily=partial(telegram_private_web_daily, os.environ),
                    workspace_enabled=lambda: (
                        _settings(os.environ).sandbox_tools_enabled
                    ),
                    computer_enabled=lambda: (
                        _settings(os.environ).sandbox_execution_enabled
                    ),
                )
            except (OSError, ValueError):
                logger.warning("Telegram 私聊提醒记录不可用")
        async with private_turn_lock(("telegram_proactive", scope)):
            sent += await _configured_greetings(scope, bot, clock(), guard)
    return sent
