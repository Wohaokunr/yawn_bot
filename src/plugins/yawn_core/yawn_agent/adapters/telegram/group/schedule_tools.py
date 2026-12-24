# ruff: noqa: TID252, TRY003 - localized tool errors are user-facing validation results.

"""Adapt the shared Agent's schedule schemas to the existing group reminder service.

The model never schedules a message. Only the original member replying to the
original Bot's preview may commit it. Plain reminders and Agent wakes reuse their
existing stores and schedulers, never each other's task IDs.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from apscheduler.triggers.cron import CronTrigger
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot_plugin_orm import get_session
from sqlalchemy import select

from src.plugins.yawn_core import reminder
from src.plugins.yawn_core.data_models.agent_scheduled_task import AgentScheduledTask
from src.plugins.yawn_core.data_models.scheduled_reminder import ScheduledReminder
from src.plugins.yawn_core.permission import can_manage_group, check_feature_permission
from src.plugins.yawn_core.platform.telegram import (
    incoming_from_telegram,
    native_message_from_telegram,
    resolve_telegram_group_actor,
)
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.schedule.hub import STATUS_LABELS, confirm_seconds
from src.plugins.yawn_core.yawn_agent.schedule.policy import load_settings
from src.plugins.yawn_core.yawn_agent.schedule.spec import (
    _cron_triggers,
    format_datetime,
)
from src.plugins.yawn_core.yawn_agent.schedule.store import (
    OPEN_STATUSES,
    STATUS_ACTIVE,
    STATUS_PAUSED,
    ScheduleRuleError,
    ScheduleUnavailableError,
    TaskDraft,
    ValidatedDraft,
    apply_draft,
    cancel_task,
    create_task,
    pause_task,
    resume_task,
    validate_draft,
)
from src.plugins.yawn_core.yawn_agent.schedule.wake import (
    TELEGRAM_AGENT_SOURCE,
    in_scheduled_wake,
)
from src.plugins.yawn_core.yawn_agent.tools.execution import ToolHandlerResult
from src.plugins.yawn_core.yawn_agent.tools.handlers.schedule import schedule_from_args
from src.yawn_telegram_adapter import Adapter

from .capture import group_agent_admission
from .schedule_wake import (
    GROUP_ADMINS_TOOL,
    GROUP_FILE_KIT,
    GROUP_FILE_PREFIX,
    GROUP_INFO_TOOL,
    GROUP_MEMBERS_TOOL,
    GROUP_NOTICES_TOOL,
    NATIVE_READ_FINGERPRINT,
    NATIVE_READ_GRANT,
    TELEGRAM_GROUP_SCHEDULE_SWITCH,
    WEB_FETCH_TOOL,
    WEB_STATUS_TOOL,
    read_fingerprint,
    scheduled_file_plan,
    scheduled_read_plan,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolExecutionContext,
    )

SWITCH = TELEGRAM_GROUP_SCHEDULE_SWITCH
_CREATE = "schedule_task"
_LIST = "list_scheduled_tasks"
_UPDATE = "update_scheduled_task"
_CANCEL = "cancel_scheduled_task"
_NOTIFY_KINDS = ("once", "daily", "weekly", "monthly", "cron")
_KINDS = (*_NOTIFY_KINDS, "interval")
_AGENT_RULE_FIELDS = frozenset({
    "every_minutes", "window_start", "window_end", "start_at", "end_at",
    "skip_dates", "max_runs",
})
_RULE = frozenset(
    {"kind", "at", "delay_minutes", "times", "weekdays", "month_days", "months", "cron"}
) | _AGENT_RULE_FIELDS
_CONTENT = frozenset({"title", "instruction", "mode"})
_FIELDS = {
    _CREATE: _CONTENT | _RULE | {"deliver_to", "dry_run"},
    _LIST: frozenset({"scope", "task_id", "limit", "include_finished"}),
    _UPDATE: _CONTENT | _RULE | {"task_id", "ref", "action"},
    _CANCEL: frozenset({"task_id", "ref"}),
}
_OPTIONS = {
    _CREATE: {"kind": _KINDS, "mode": ("notify", "agent"), "deliver_to": ("group",)},
    _LIST: {"scope": ("mine",)},
    _UPDATE: {
        "action": ("pause", "resume", "edit"),
        "mode": ("notify", "agent"),
        "kind": _KINDS,
    },
}
_GROUP_READ_PREVIEWS = {
    WEB_STATUS_TOOL: "只查看本群搜索配置和本人配额，不访问互联网、不读取全站账单。",
    GROUP_NOTICES_TOOL: "到点仅读本 Bot 已确认发布的本群公告，不读置顶或群历史。",
    GROUP_INFO_TOOL: "启用群定时只读工具时，仅查询本群名称和人数。",
    GROUP_ADMINS_TOOL: "到点仅查询本群已授权的非匿名人类管理员，结果只回本群。",
    GROUP_MEMBERS_TOOL: (
        "到点仅列本群部分已登记且授权的当前成员，不显示账号 ID，只回本群。"
    ),
}
_SCOPE = tuple[int, int, int]  # canonical member, room, Bot
_KEY = tuple[str, int, int]  # native Bot, room, member
_AGENT_REF = re.compile(r"A[1-9][0-9]{0,17}")
_AGENT_COMMAND = re.compile(r"(改任务|暂停|恢复|取消) (A[1-9][0-9]{0,17})(?: (.+))?")
_AGENT_HELP = (
    "用法：/定时提醒 Agent 列表、新建 JSON、改任务 A编号 JSON、"
    "暂停 A编号、恢复 A编号、取消 A编号。只改标题或说明可省略时间规则。"
)


@dataclass(frozen=True, slots=True)
class _Proposal:
    scope: _SCOPE
    receipt: int
    expires: float
    name: str
    args: dict[str, Any]
    previous: tuple[Any, ...] | None


_pending: dict[_KEY, _Proposal] = {}


def _key(bot: Bot, event: GroupMessageEvent) -> _KEY:
    return bot.self_id, event.chat.id, event.from_.id


def _original(bot: Bot, event: GroupMessageEvent) -> bool:
    native = native_message_from_telegram(event)
    return (
        os.getenv(SWITCH) == "1"
        and isinstance(bot.adapter, Adapter)
        and bot.adapter.allows_group_dialogue(bot, event.chat.id)
        and not event.has_protected_content
        and not event.forward_date
        and not event.forward_from
        and not event.forward_sender_name
        and not (native and native.forward_origin)
        and not event.via_bot
    )


async def _admitted(bot: Bot, event: GroupMessageEvent, db: Any, scope: _SCOPE) -> bool:
    if not _original(bot, event) or in_scheduled_wake():
        return False
    incoming = incoming_from_telegram(event)
    if incoming is None:
        return False
    admission = await group_agent_admission(db, incoming, bot_id=int(bot.self_id))
    if admission is None or admission[:3] != scope:
        return False
    user, room, _ = scope
    policy = load_settings()
    if not policy.enabled or not policy.group_open(room):
        return False
    if not await check_feature_permission(user, room, "reminder", db):
        return False
    actor = await resolve_telegram_group_actor(bot, event)
    return actor is not None and can_manage_group(actor)


def _rows(scope: _SCOPE, bot: Bot) -> Any:
    return select(ScheduledReminder).where(
        ScheduledReminder.group_id == scope[1],
        ScheduledReminder.creator_user_id == scope[0],
        ScheduledReminder.target_type == "group",
        ScheduledReminder.target_user_id.is_(None),
        ScheduledReminder.message_segments[0]["telegram_bot_id"].as_string()
        == bot.self_id,
    )


async def _owned(
    db: Any, scope: _SCOPE, bot: Bot, args: dict[str, Any]
) -> ScheduledReminder:
    rid = args.get("task_id")
    row = (
        await db.scalar(_rows(scope, bot).where(ScheduledReminder.id == rid))
        if rid
        else None
    )
    if row is None:
        raise ValueError("没有找到你在本群通过这个 Bot 创建的提醒。")
    return row


def _version(row: ScheduledReminder) -> tuple[Any, ...]:
    return (
        row.name,
        row.updated_at,
        row.enabled,
        row.run_at,
        row.cron_expression,
        row.message_segments,
    )


def _view(row: ScheduledReminder) -> dict[str, Any]:
    finished = (
        row.schedule_type == "once" and not row.enabled and row.last_run_at is not None
    )
    return {
        "task_id": row.id,
        "title": row.name,
        "schedule": reminder._schedule_from_reminder(row).display,
        "status": "finished" if finished else ("active" if row.enabled else "paused"),
    }


def _native(draft: ValidatedDraft) -> reminder.ScheduleSpec:
    spec = draft.spec
    if spec.kind == "once":
        return reminder.ScheduleSpec("once", run_at=spec.at, display=draft.description)
    # Use the same computed QQ trigger, including its standard-cron weekday mapping.
    # Existing reminder records store precisely one APScheduler crontab, not an OR.
    trigger = _cron_triggers(spec)
    if not isinstance(trigger, CronTrigger):
        raise ValueError("这条群提醒每次只能设一个钟点；不同钟点请分别设置。")  # noqa: TRY004
    fields = {field.name: str(field) for field in trigger.fields}
    cron = " ".join(
        fields[k] for k in ("minute", "hour", "day", "month", "day_of_week")
    )
    return reminder.ScheduleSpec(
        "recurring", cron_expression=cron, display=draft.description
    )


def _draft(args: dict[str, Any]) -> ValidatedDraft:
    mode = args.get("mode")
    if mode not in {"notify", "agent"}:
        raise ValueError("请选择原文提醒（notify）或到点唤醒 Agent（agent）。")
    kind = args.get("kind")
    if mode == "notify" and (
        kind not in _NOTIFY_KINDS or _AGENT_RULE_FIELDS & args.keys()
    ):
        raise ValueError("高级时间规则只用于 Agent 任务；原文提醒保持原有规则。")
    required_fields = {
        "once": {"at", "delay_minutes"},
        "daily": {"times"},
        "weekly": {"times", "weekdays"},
        "monthly": {"times", "month_days", "months"},
        "cron": {"cron"},
        "interval": {"every_minutes", "window_start", "window_end"},
    }
    if mode == "agent" and kind != "once":
        required_fields = {
            name: fields | {"start_at", "end_at", "skip_dates", "max_runs"}
            for name, fields in required_fields.items()
        }
    if (
        kind not in required_fields
        or (args.keys() & _RULE) - {"kind"} - required_fields[kind]
    ):
        raise ValueError("此时间规则含有不适用的参数。")
    if kind == "once" and args.get("at") and args.get("delay_minutes") is not None:
        raise ValueError("单次提醒请在 at 和 delay_minutes 中选一个。")
    return validate_draft(
        TaskDraft(
            instruction=args.get("instruction", ""),
            title=args.get("title", ""),
            schedule=schedule_from_args(args),
            mode=mode,
            max_runs=args.get("max_runs"),
            mention_creator=False,
        ),
        settings=load_settings(),
        now=now_beijing(),
    )


def _text_data(row: ScheduledReminder) -> dict[str, Any]:
    part = row.message_segments[0]
    data = part.get("data")
    if (
        part.get("type") != "text"
        or not isinstance(data, dict)
        or not isinstance(data.get("text"), str)
    ):
        raise ValueError("这条提醒没有可编辑的纯文本正文。")
    return data


def _edit_content(args: dict[str, Any], row: ScheduledReminder) -> tuple[str, str]:
    from src.plugins.yawn_core.yawn_agent.schedule.store import (
        clean_title,
        validate_instruction,
    )

    if args.get("instruction") and row.message_segments[0].get("telegram_mentions"):
        raise ValueError("此提醒含文本定位的点名；请通过原提醒命令更换正文。")
    body = validate_instruction(args.get("instruction", _text_data(row)["text"]))
    return (clean_title(args["title"], body) if "title" in args else row.name), body


def _agent_rows(scope: _SCOPE) -> Any:
    user, room, bot = scope
    return select(AgentScheduledTask).where(
        AgentScheduledTask.group_id == room,
        AgentScheduledTask.bot_id == bot,
        AgentScheduledTask.creator_user_id == user,
        AgentScheduledTask.source_kind == TELEGRAM_AGENT_SOURCE,
        AgentScheduledTask.mode == "agent",
    )


async def _agent_row(
    db: Any, scope: _SCOPE, task_id: int, *, lock: bool = False,
) -> AgentScheduledTask:
    query = _agent_rows(scope).where(AgentScheduledTask.id == task_id)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise ValueError("未找到本人在本群通过此 Bot 建立的 Agent 任务。")
    return row


def _canonical_worker_instruction(instruction: str) -> str:
    """Map QQ family syntax to the existing exact group grant before preview."""
    family, _, source = instruction.partition(" ")
    if family == "用[web]":
        from ..private.worker_tools import parse_scoped_web_grant

        if grant := parse_scoped_web_grant(source):
            return f"用[{grant[0]}] {grant[1]}"
        raise ValueError("请只填写一个有效的固定搜索词或公开网址。")
    if family == "用[computer]":
        from ..file_grants import parse_scoped_computer_grant

        grant = parse_scoped_computer_grant(source, allow_pdf=True)
        if grant is not None and grant[0] == GROUP_FILE_KIT:
            return f"{GROUP_FILE_PREFIX} {grant[1]}"
        raise ValueError(
            "请指定本群本人入箱的文件，以及支持的原 QQ 文件能力。",
        )
    return instruction


def _agent_edit_draft(
    payload: dict[str, Any], row: AgentScheduledTask,
) -> ValidatedDraft:
    # Original QQ edits without a new kind retain the normalized rule, not
    # delay_minutes relative to confirmation. Never copy native read grants.
    if payload.keys() - (_CONTENT | {"max_runs"}) or not (
        payload.keys() & {"title", "instruction", "max_runs"}
    ):
        raise ValueError("改时间请提供 kind 和完整时间规则；也可只改标题、说明或次数。")
    if row.schedule_kind == "once" and "max_runs" in payload:
        raise ValueError("单次任务不能修改次数。")
    return validate_draft(
        TaskDraft(
            instruction=payload.get("instruction", row.instruction),
            title=payload.get("title", row.title),
            mode="agent", mention_creator=False,
            schedule=dict(row.schedule),
            max_runs=payload.get("max_runs", row.max_runs),
        ),
        settings=load_settings(), now=now_beijing(),
        anchor=row.created_at, run_count=row.run_count,
    )


def _agent_preview_draft(
    args: dict[str, Any], row: AgentScheduledTask | None,
) -> ValidatedDraft:
    normalized = {**args, "mode": "agent"}
    if row is not None and "kind" in normalized:
        normalized.setdefault("title", row.title)
        normalized.setdefault("instruction", row.instruction)
        if (row.schedule_kind != "once" and row.max_runs
                and normalized.get("kind") != "once"):
            normalized.setdefault("max_runs", row.max_runs)
    if normalized.keys() - (_CONTENT | _RULE | {"dry_run", "deliver_to"}):
        raise ValueError("Agent 任务只接受标题、说明和完整时间规则。")
    if "max_runs" in normalized and (
        type(normalized["max_runs"]) is not int or normalized["max_runs"] < 1
    ):
        raise ValueError("运行次数上限必须为正整数。")
    instruction = normalized.get("instruction")
    if isinstance(instruction, str):
        normalized["instruction"] = _canonical_worker_instruction(instruction.strip())
    return (
        _agent_edit_draft(normalized, row)
        if row is not None and "kind" not in normalized
        else _draft(normalized)
    )


def _agent_operation(
    args: dict[str, Any], row: AgentScheduledTask | None = None,
) -> tuple[str, dict[str, Any], tuple[Any, ...] | None]:
    draft = _agent_preview_draft(args, row)
    label = f"修改本群 Agent 任务 A{row.id}" if row else "新建本群 Agent 任务"
    payload = {
        "title": draft.title, "instruction": draft.instruction,
        "mode": "agent", "schedule": draft.spec.as_dict(),
        "max_runs": draft.max_runs,
    }
    if row is not None:
        payload.update(action="edit", task_id=row.id, replace_rule="kind" in args)
    plan = scheduled_read_plan(draft.instruction)
    reads = "不调用工具。"
    if file_plan := scheduled_file_plan(draft.instruction):
        reads = "只在离线虚拟电脑读取指定文件，不改原件，新附件只回本群。"
        reads += "".join(
            _GROUP_READ_PREVIEWS[tool] for tool in sorted(file_plan.readers)
        )
        if file_plan.readers:
            reads += "同群查询通过才处理文件，查询摘要附在同一条文档消息里。"
    elif draft.instruction.startswith(GROUP_FILE_PREFIX):
        raise ValueError("请指定本群本人入箱的文件，以及支持的原 QQ 文件能力。")
    elif plan is not None:
        reads = "".join(
            _GROUP_READ_PREVIEWS[tool] for tool in sorted(plan.names)
            if tool in _GROUP_READ_PREVIEWS
        )
        for name, _, target in plan.web_grants:
            if name == WEB_FETCH_TOOL:
                reads += f"到点只读一次「{target}」首段，不打开其他链接，结果只回本群。"
            else:
                note = "不打开网页" if len(plan.web_grants) == 1 else "不跟随结果链接"
                reads += f"到点只搜索一次「{target}」，{note}，结果只回本群。"
    elif draft.instruction.startswith("用["):
        raise ValueError(
            "请选择已支持的同群只读工具，每项须指定有效的固定搜索词或公开网址。"
            "同群工具和网页组合时，说明用 JSON 写 goal 和 "
            "query（搜索）或 target（网页）。"
        )
    if payload.get("replace_rule"):
        reads += "替换时间规则，运行次数重新计算。"
    summary = (
        f"{label}：{draft.title}\n时间（北京）：{draft.description}"
        f"\n到点由 Agent 处理并回复本群：{draft.instruction}"
        f"\n只有开启定时群上下文才会参考同群近期文本。{reads}"
    )
    return summary, payload, (row.revision,) if row else None


def _confirmed_read_metadata(instruction: str) -> dict[str, Any]:
    # Only the native confirmation writer can add this private metadata.
    # Ordinary QQ/WebUI editing rebuilds the schedule and drops this grant.
    if file_plan := scheduled_file_plan(instruction):
        return {
            NATIVE_READ_GRANT: file_plan.grant,
            NATIVE_READ_FINGERPRINT: read_fingerprint(instruction),
        }
    if plan := scheduled_read_plan(instruction):
        return {
            NATIVE_READ_GRANT: plan.grant,
            NATIVE_READ_FINGERPRINT: read_fingerprint(instruction),
        }
    return {}


def _agent_draft_from_preview(args: dict[str, Any]) -> TaskDraft:
    return TaskDraft(
        instruction=args["instruction"], title=args["title"],
        schedule=args["schedule"], max_runs=args.get("max_runs"),
        mode="agent", mention_creator=False,
    )


async def _prepare_agent_change(
    name: str, args: dict[str, Any], db: Any, scope: _SCOPE,
) -> tuple[str, dict[str, Any], tuple[Any, ...] | None]:
    ref = args.get("ref")
    if not isinstance(ref, str) or not _AGENT_REF.fullmatch(ref) or "task_id" in args:
        raise ValueError("请单独使用已有的 Agent 编号，例如 ref=A12。")
    if args.get("mode", "agent") != "agent":
        raise ValueError("不能把 Agent 任务改成原文提醒。")
    row = await _agent_row(db, scope, int(ref[1:]))
    if row.status not in OPEN_STATUSES:
        raise ValueError("Agent 任务已结束。")
    action = "cancel" if name == _CANCEL else args.get("action", "edit")
    if action in {"pause", "resume", "cancel"}:
        if args.keys() - {"ref", "action", "mode"}:
            raise ValueError("暂停、恢复或取消时不能附带修改。")
        verb = {"pause": "暂停", "resume": "恢复", "cancel": "取消"}[action]
        return (
            f"{verb}本群 Agent 任务 {ref}：{row.title}",
            {"action": action, "task_id": row.id, "mode": "agent"},
            (row.revision,),
        )
    if action != "edit":
        raise ValueError("不支持这个 Agent 任务操作。")
    payload = {k: v for k, v in args.items() if k not in {"ref", "action"}}
    return _agent_operation(payload, row)


def _agent_view(row: AgentScheduledTask) -> dict[str, Any]:
    return {
        "ref": f"A{row.id}", "title": row.title, "schedule": row.description,
        "status": STATUS_LABELS.get(row.status, row.status),
        "next_run_at": format_datetime(row.next_run_at) if row.next_run_at else None,
        "run_count": row.run_count, "last_result": row.last_result,
    }


async def _write_agent(
    proposal: _Proposal, db: Any, event: GroupMessageEvent,
) -> str:
    args = proposal.args
    user, room, bot = proposal.scope
    now = now_beijing()
    if proposal.name == _CREATE:
        row, reused, _ = await create_task(
            db, group_id=room, bot_id=bot, creator_user_id=user,
            creator_name=event.from_.first_name,
            draft=_agent_draft_from_preview(args),
            settings=load_settings(), now=now, source_kind=TELEGRAM_AGENT_SOURCE,
            match_bot_for_reuse=True,
            scoped_metadata=_confirmed_read_metadata(args["instruction"]),
        )
        task_id, title = row.id, row.title
        await db.commit()
        verb = "已有" if reused else "已创建"
        return f"{verb}本群 Agent 任务 A{task_id}：{title}。"
    row = await _agent_row(db, proposal.scope, args["task_id"], lock=True)
    if (row.revision,) != proposal.previous or row.status not in OPEN_STATUSES:
        return "Agent 任务已变化或已结束，请重新查看。"
    action = args["action"]
    if action == "edit":
        restart = args.get("replace_rule") is True
        validated = validate_draft(
            _agent_draft_from_preview(args), settings=load_settings(), now=now,
            anchor=now if restart else row.created_at,
            run_count=0 if restart else row.run_count,
        )
        if restart:
            row.created_at = now
            row.run_count = 0
        apply_draft(row, validated, now=now, restart=restart)
        row.schedule = {**row.schedule, **_confirmed_read_metadata(row.instruction)}
        label = "已修改"
    elif action == "pause" and row.status == STATUS_ACTIVE:
        pause_task(row, now=now, reason="创建者在 Telegram 群确认暂停")
        label = "已暂停"
    elif action == "resume" and row.status == STATUS_PAUSED:
        if not load_settings().allow_agent_mode:
            return "当前未开放 Agent 定时任务，尚未恢复。"
        label = "已恢复" if resume_task(row, now=now) else "规则已无下一次，任务已结束"
    elif action == "cancel":
        cancel_task(
            row, now=now, by_user_id=user, reason="创建者在 Telegram 群确认取消",
        )
        label = "已取消"
    else:
        return "当前状态不支持该操作。"
    task_id = row.id
    await db.commit()
    return f"{label}本群 Agent 任务 A{task_id}。"


async def _send_preview(  # noqa: PLR0913, PLR0917 - exact origin and proposal
    bot: Bot,
    event: GroupMessageEvent,
    scope: _SCOPE,
    name: str,
    preview: tuple[str, dict[str, Any], tuple[Any, ...] | None],
    permitted: Callable[[], Awaitable[bool]],
) -> bool:
    adapter = bot.adapter
    if not isinstance(adapter, Adapter):
        return False
    summary, args, previous = preview
    text = f"{summary}\n要执行，请本人回复此预览并发送 /定时提醒 确认。"
    receipt = await adapter.send_guarded_group_agent_text(
        bot, chat_id=event.chat.id, text=text, before_attempt=permitted,
        verify_sent_text=args.get("mode") == "agent",
    )
    if not receipt:
        return False
    now = time.monotonic()
    for key in [key for key, item in _pending.items() if item.expires <= now]:
        del _pending[key]
    _pending[_key(bot, event)] = _Proposal(
        scope, receipt, now + confirm_seconds(), name, args, previous,
    )
    return True


async def native_group_agent_schedule(
    bot: Bot, event: GroupMessageEvent, db: Any, argument: str,
) -> str:
    incoming = incoming_from_telegram(event)
    if incoming is None:
        return "未获准操作本群 Agent 任务。"
    admission = await group_agent_admission(db, incoming, bot_id=int(bot.self_id))
    if admission is None or not await _admitted(bot, event, db, admission[:3]):
        return "未获准操作本群 Agent 任务。"
    scope = admission[:3]

    async def permitted() -> bool:
        async with get_session() as current:
            return await _admitted(bot, event, current, scope)

    if argument == "列表":
        rows = (await db.scalars(
            _agent_rows(scope).order_by(AgentScheduledTask.id.desc()).limit(10)
        )).all()
        text = "\n".join(
            f"A{row.id} {row.title}：{STATUS_LABELS.get(row.status, row.status)}；下次 "
            f"{format_datetime(row.next_run_at) if row.next_run_at else '无'}"
            for row in rows
        ) or "没有本群 Agent 任务。"
        adapter = bot.adapter
        if isinstance(adapter, Adapter):
            await adapter.send_guarded_group_agent_text(
                bot, chat_id=event.chat.id, text=text, before_attempt=permitted,
            )
        return ""
    if argument.startswith("新建 "):
        name = _CREATE
        args = _agent_json(argument.removeprefix("新建 "))
        preview = _agent_operation(args)
    elif match := _AGENT_COMMAND.fullmatch(argument):
        name = _UPDATE
        verb, tag, raw = match.groups()
        if verb == "改任务" and raw:
            preview = await _prepare_agent_change(
                name, {"ref": tag, **_agent_json(raw)}, db, scope
            )
        elif verb != "改任务" and not raw:
            action = {"暂停": "pause", "恢复": "resume", "取消": "cancel"}[verb]
            name = _CANCEL if action == "cancel" else _UPDATE
            preview = await _prepare_agent_change(
                name, {"ref": tag, "action": action}, db, scope
            )
        else:
            return _AGENT_HELP
    else:
        return _AGENT_HELP
    sent = await _send_preview(bot, event, scope, name, preview, permitted)
    return "" if sent else "未发出可确认的 Agent 任务预览。"


def _agent_json(raw: str) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict) or data.keys() - ((_CONTENT - {"mode"}) | _RULE):
        raise ValueError("请输入包含完整时间规则和任务说明的 JSON 对象。")
    return data


async def _prepare(
    name: str,
    args: dict[str, Any],
    db: Any,
    bot: Bot,
    scope: _SCOPE,
) -> tuple[str, dict[str, Any], tuple[Any, ...] | None]:
    args = args.copy()
    if name == _CREATE and args.get("mode") == "agent":
        return _agent_operation(args)
    if name in {_UPDATE, _CANCEL} and "ref" in args:
        return await _prepare_agent_change(name, args, db, scope)
    if name == _UPDATE and args.get("mode") == "agent":
        raise ValueError("修改 Agent 任务须使用 A 开头的 ref，不能使用原文提醒编号。")
    row = None if name == _CREATE else await _owned(db, scope, bot, args)
    if name == _CANCEL or (
        name == _UPDATE and args.get("action") in {"pause", "resume"}
    ):
        if args.keys() - {"task_id", "action"}:
            raise ValueError("请勿在暂停、恢复或取消操作中夹带其他修改。")
        verb = (
            "删除"
            if name == _CANCEL
            else ("暂停" if args["action"] == "pause" else "恢复")
        )
        assert row is not None
        return f"{verb}本群提醒 [{row.id}] {row.name}", args, _version(row)
    if row is None or "kind" in args:
        if row is not None:
            args["title"], args["instruction"] = _edit_content(args, row)
            args.setdefault("mode", "notify")
        data = _draft(args)
        schedule = _native(data)
        title, body = data.title, data.instruction
        # Relative times are frozen at preview, not recomputed from the confirmation.
        args = {
            **({"task_id": row.id} if row is not None else {}),
            "mode": "notify",
            "title": title,
            "instruction": body,
            **data.spec.as_dict(),
        }
    else:
        if args.keys() - {"action", "task_id", "title", "instruction", "mode"} or not (
            {"title", "instruction"} & args.keys()
        ):
            raise ValueError(
                "改时间请给出 kind 和完整的新规则；改正文或标题请给出新内容。"
            )
        if args.get("mode", "notify") != "notify":
            raise ValueError("仅支持原文提醒。")
        title, body = _edit_content(args, row)
        schedule = reminder._schedule_from_reminder(row)
    label = "新建" if row is None else f"修改 [{row.id}]"
    return (
        f"{label}本群提醒：{title}\n时间（北京）：{schedule.display}\n到点发送：{body}",
        args,
        _version(row) if row else None,
    )


async def _write(
    proposal: _Proposal, db: Any, bot: Bot, event: GroupMessageEvent
) -> str:
    args = proposal.args
    user, room, _ = proposal.scope
    if args.get("mode") == "agent":
        return await _write_agent(proposal, db, event)
    if proposal.name == _CREATE:
        data = _draft(args)
        row = await reminder._create_reminder(
            db,
            group_id=room,
            creator_user_id=user,
            name=data.title,
            schedule=_native(data),
            target_type="group",
            target_user_id=None,
            message=data.instruction,
            telegram_bot_id=bot.self_id,
        )
        return f"已创建本群提醒 [{row.id}] {row.name}。"
    row = await _owned(db, proposal.scope, bot, args)
    if _version(row) != proposal.previous:
        return "提醒已变化，请重新查看后确认。"
    if proposal.name == _UPDATE and args.get("action", "edit") == "edit":
        draft = reminder._draft_from_reminder(row)
        draft.name, body = _edit_content(args, row)
        if "kind" in args:
            draft.schedule = _native(_draft(args))
        if "instruction" in args:
            part = row.message_segments[0]
            draft.message_payload = [
                {**part, "data": {**_text_data(row), "text": body}}
            ]
        await reminder._update_reminder(db, row, draft)
        return f"已修改本群提醒 [{row.id}]。"
    from src.plugins.yawn_core.telegram_reminder import _manage

    action = (
        "确认删除"
        if proposal.name == _CANCEL
        else ("停用" if args["action"] == "pause" else "启用")
    )
    return await _manage(db, room, user, bot.self_id, f"{action} {row.id}", event=event)


async def confirm_group_schedule(
    bot: Bot, event: GroupMessageEvent, db: Any, scope: tuple[int, int]
) -> str:
    key = _key(bot, event)
    pending = _pending.get(key)
    quote = event.reply_to_message
    if (
        pending is None
        or pending.expires <= time.monotonic()
        or pending.scope[:2] != scope
        or not isinstance(quote, GroupMessageEvent)
        or quote.chat.id != event.chat.id
        or not quote.from_.is_bot
        or str(quote.from_.id) != bot.self_id
        or quote.message_id != pending.receipt
        or event.message_id <= pending.receipt
        or not _original(bot, event)
    ):
        return "请本人在原群回复该 Bot 最新的提醒预览并发送 /定时提醒 确认。"
    # Consume before awaiting: duplicate deliveries cannot apply twice.
    del _pending[key]
    if not await _admitted(bot, event, db, pending.scope):
        return "你当前没有确认这个群提醒的权限。"
    try:
        return await _write(pending, db, bot, event)
    except ScheduleRuleError as exc:
        return str(exc)
    except ScheduleUnavailableError:
        return "Agent 定时任务存储暂不可用。"


def schedule_bindings(  # noqa: C901, PLR0913 - event-bound transport port
    *,
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    group_id: int,
    user_id: int,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
) -> dict[str, NativeToolBinding]:
    from src.plugins.yawn_core.yawn_agent.tools.execution import NativeToolBinding

    adapter = bot.adapter
    if (
        not isinstance(adapter, Adapter)
        or not _original(bot, event)
        or incoming_from_telegram(event) != incoming
    ):
        return {}
    scope = (user_id, group_id, bot_id)

    async def permitted() -> bool:
        if not await allowed():
            return False
        async with get_session() as db:
            return await _admitted(bot, event, db, scope)

    def binding(name: str) -> NativeToolBinding:
        async def execute(
            args: dict[str, Any], ctx: ToolExecutionContext
        ) -> ToolHandlerResult:
            if (
                ctx.actor_user_id != user_id
                or ctx.group_id != group_id
                or ctx.session is None
                or not await permitted()
            ):
                raise PermissionError("没有本群、本 Bot 或当前成员的提醒权限。")
            if args.keys() - _FIELDS[name] or any(
                k in args and args[k] not in v
                for k, v in _OPTIONS.get(name, {}).items()
            ):
                raise ValueError("不支持此群提醒操作。")
            db = ctx.session
            if name == _LIST:
                if args.get("task_id"):
                    return ToolHandlerResult(
                        {"task": _view(await _owned(db, scope, bot, args))}
                    )
                query = _rows(scope, bot)
                if not args.get("include_finished"):
                    query = query.where(
                        ~(
                            (ScheduledReminder.schedule_type == "once")
                            & ScheduledReminder.enabled.is_(False)
                            & ScheduledReminder.last_run_at.is_not(None)
                        )
                    )
                rows = (
                    await db.scalars(
                        query.order_by(ScheduledReminder.id).limit(
                            int(args.get("limit", 10))
                        )
                    )
                ).all()
                agent_query = _agent_rows(scope)
                if not args.get("include_finished"):
                    agent_query = agent_query.where(
                        AgentScheduledTask.status.in_(OPEN_STATUSES)
                    )
                agent_rows = (await db.scalars(
                    agent_query.order_by(AgentScheduledTask.id).limit(
                        int(args.get("limit", 10))
                    )
                )).all()
                return ToolHandlerResult({
                    "scope": "mine", "tasks": [_view(row) for row in rows],
                    "agent_tasks": [_agent_view(row) for row in agent_rows],
                })
            summary, normalized, previous = await _prepare(name, args, db, bot, scope)
            if args.get("dry_run"):
                return ToolHandlerResult(
                    {"dry_run": True, "executed": False, "preview": summary}
                )
            if not await _send_preview(
                bot, event, scope, name, (summary, normalized, previous), permitted,
            ):
                return ToolHandlerResult({"proposed": False, "executed": False})
            return ToolHandlerResult(
                {
                    "proposed": True,
                    "executed": False,
                    "requires_user_confirmation": True,
                }
            )

        return NativeToolBinding(
            available=permitted,
            execute=execute,
            fields=frozenset(_FIELDS[name]),
            options=_OPTIONS.get(name, {}),
            propose_only=name != _LIST,
            property_overrides={
                "ref": {"type": "string", "maxLength": 19,
                        "pattern": r"^A[1-9][0-9]{0,17}$",
                        "description": "计划任务 A 编号，从 Agent 任务列表获取。"}
            } if name in {_UPDATE, _CANCEL} else {},
            platform_description={
                _LIST: "查看本群本人在此 Bot 的普通提醒与 Agent 任务。"
                       "普通提醒用 task_id；Agent 任务用 A 开头的 ref。",
                _UPDATE: "建议改期、暂停或恢复；只改本人。普通提醒用 task_id；"
                         "Agent 任务用 A 开头的 ref；修改 Agent 任务给出完整时间规则。",
                _CANCEL: "建议取消本群本人任务；普通提醒用 task_id，Agent 任务用 ref。",
            }.get(name),
        )

    return {name: binding(name) for name in _FIELDS}
