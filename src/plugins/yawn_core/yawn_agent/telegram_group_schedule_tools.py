# ruff: noqa: TRY003 - localized tool errors are user-facing validation results.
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
from nonebot.adapters.onebot.v11 import Message, MessageSegment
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
from src.yawn_telegram_adapter import Adapter

from .context import now_beijing
from .schedule_hub import STATUS_LABELS, confirm_seconds
from .schedule_policy import load_settings
from .schedule_spec import _cron_triggers, format_datetime
from .schedule_store import (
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
from .schedule_wake import TELEGRAM_AGENT_SOURCE, in_scheduled_wake
from .telegram_group_capture import group_agent_admission
from .telegram_group_schedule_wake import (
    GROUP_ADMINS_TOOL,
    GROUP_FILE_KIT,
    GROUP_FILE_PREFIX,
    GROUP_INFO_TOOL,
    NATIVE_READ_GRANT,
    SCHEDULED_WEB_TOOLS,
    TELEGRAM_GROUP_SCHEDULE_SWITCH,
    WEB_FETCH_TOOL,
    scheduled_read_request,
    scheduled_web_argument,
)
from .tool_execution import ToolHandlerResult
from .tool_handlers.schedule import schedule_from_args

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .tool_execution import NativeToolBinding, ToolExecutionContext

SWITCH = TELEGRAM_GROUP_SCHEDULE_SWITCH
_CREATE = "schedule_task"
_LIST = "list_scheduled_tasks"
_UPDATE = "update_scheduled_task"
_CANCEL = "cancel_scheduled_task"
_KINDS = ("once", "daily", "weekly", "monthly", "cron")
_RULE = frozenset(
    {"kind", "at", "delay_minutes", "times", "weekdays", "month_days", "months", "cron"}
)
_CONTENT = frozenset({"title", "instruction", "mode"})
_FIELDS = {
    _CREATE: _CONTENT | _RULE | {"deliver_to", "dry_run"},
    _LIST: frozenset({"scope", "task_id", "limit", "include_finished"}),
    _UPDATE: _CONTENT | _RULE | {"task_id", "action"},
    _CANCEL: frozenset({"task_id"}),
}
_OPTIONS = {
    _CREATE: {"kind": _KINDS, "mode": ("notify", "agent"), "deliver_to": ("group",)},
    _LIST: {"scope": ("mine",)},
    _UPDATE: {
        "action": ("pause", "resume", "edit"),
        "mode": ("notify",),
        "kind": _KINDS,
    },
}
_SCOPE = tuple[int, int, int]  # canonical member, room, Bot
_KEY = tuple[str, int, int]  # native Bot, room, member
_AGENT_COMMAND = re.compile(r"(改任务|暂停|恢复|取消) (A[1-9][0-9]{0,17})(?: (.+))?")
_AGENT_HELP = (
    "用法：/定时提醒 Agent 列表、新建 JSON、改任务 A编号 JSON、"
    "暂停 A编号、恢复 A编号、取消 A编号。"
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
    required_fields = {
        "once": {"at", "delay_minutes"},
        "daily": {"times"},
        "weekly": {"times", "weekdays"},
        "monthly": {"times", "month_days", "months"},
        "cron": {"cron"},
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
    from .schedule_store import clean_title, validate_instruction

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


def _agent_operation(  # noqa: C901 - approved native operations
    args: dict[str, Any], row: AgentScheduledTask | None = None,
) -> tuple[str, dict[str, Any], tuple[Any, ...] | None]:
    normalized = {**args, "mode": "agent"}
    if row is not None:
        normalized.setdefault("title", row.title)
        normalized.setdefault("instruction", row.instruction)
    if normalized.keys() - (_CONTENT | _RULE | {"dry_run", "deliver_to"}):
        raise ValueError("Agent 任务只接受标题、说明和完整时间规则。")
    draft = _draft(normalized)
    label = f"修改本群 Agent 任务 A{row.id}" if row else "新建本群 Agent 任务"
    payload = {
        "title": draft.title, "instruction": draft.instruction,
        "mode": "agent", **draft.spec.as_dict(),
    }
    if row is not None:
        payload.update(action="edit", task_id=row.id)
    request = scheduled_read_request(draft.instruction)
    reads = "不调用工具。"
    if draft.instruction.startswith(GROUP_FILE_PREFIX):
        from .telegram_private_background_tasks import approved_telegram_file_kit

        source = draft.instruction.removeprefix(GROUP_FILE_PREFIX).strip()
        if approved_telegram_file_kit(source) is None:
            raise ValueError("请指定一个本群本人入箱 CSV 和原转换或作图能力。")
        reads = "只在离线虚拟电脑读取指定 CSV，不改原件，新附件只回本群。"
    elif request is not None:
        name, value = request
        if not value or not value.isprintable():
            raise ValueError("请完整填写定时工具目标。")
        if name == GROUP_INFO_TOOL:
            reads = "启用群定时只读工具时，仅查询本群名称和人数。"
        elif name == GROUP_ADMINS_TOOL:
            reads = "到点仅查询本群已授权的非匿名人类管理员，结果只回本群。"
        elif name in SCHEDULED_WEB_TOOLS:
            if scheduled_web_argument(name, value) is None:
                raise ValueError("请填写有效的固定搜索词或公开网址。")
            reads = (
                f"到点只读一次「{value}」首段，不打开其他链接，结果只回本群。"
                if name == WEB_FETCH_TOOL
                else f"到点只搜索一次「{value}」，不打开网页，结果只回本群。"
            )
    summary = (
        f"{label}：{draft.title}\n时间（北京）：{draft.description}"
        f"\n到点由 Agent 处理并回复本群：{draft.instruction}"
        f"\n只有开启定时群上下文才会参考同群近期文本。{reads}"
    )
    return summary, payload, (row.revision,) if row else None


def _confirmed_read_metadata(instruction: str) -> dict[str, Any]:
    # Only the native confirmation writer can add this private metadata.
    # Ordinary QQ/WebUI editing rebuilds the schedule and drops this grant.
    if instruction.startswith(GROUP_FILE_PREFIX):
        return {NATIVE_READ_GRANT: GROUP_FILE_KIT}
    if request := scheduled_read_request(instruction):
        return {NATIVE_READ_GRANT: request[0]}
    return {}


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
            draft=TaskDraft(
                instruction=args["instruction"], title=args["title"],
                schedule=schedule_from_args(args), mode="agent", mention_creator=False,
            ),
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
        apply_draft(row, _draft(args), now=now)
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


async def native_group_agent_schedule(  # noqa: C901, PLR0911 - native command dispatch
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
        row = await _agent_row(db, scope, int(tag[1:]))
        if row.status not in OPEN_STATUSES:
            return "Agent 任务已结束。"
        if verb == "改任务" and raw:
            preview = _agent_operation(_agent_json(raw), row)
        elif verb != "改任务" and not raw:
            action = {"暂停": "pause", "恢复": "resume", "取消": "cancel"}[verb]
            preview = (
                f"{verb}本群 Agent 任务 {tag}：{row.title}",
                {"action": action, "task_id": row.id, "mode": "agent"},
                (row.revision,),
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
            message=Message(MessageSegment.text(data.instruction)),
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
    from .tool_execution import NativeToolBinding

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
                return ToolHandlerResult(
                    {"scope": "mine", "tasks": [_view(row) for row in rows]}
                )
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
        )

    return {name: binding(name) for name in _FIELDS}
