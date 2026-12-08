# ruff: noqa: TRY003 - localized tool errors are user-facing validation results.
"""Adapt the shared Agent's schedule schemas to the existing group reminder service.

The model never schedules a message. Only the original member replying to the
original Bot's preview may submit it to the same reminder store used by /定时提醒.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from apscheduler.triggers.cron import CronTrigger
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot_plugin_orm import get_session
from sqlalchemy import select

from src.plugins.yawn_core import reminder
from src.plugins.yawn_core.data_models.scheduled_reminder import ScheduledReminder
from src.plugins.yawn_core.permission import can_manage_group, check_feature_permission
from src.plugins.yawn_core.platform.telegram import (
    incoming_from_telegram,
    native_message_from_telegram,
    resolve_telegram_group_actor,
)
from src.yawn_telegram_adapter import Adapter

from .context import now_beijing
from .schedule_hub import confirm_seconds
from .schedule_policy import load_settings
from .schedule_spec import _cron_triggers
from .schedule_store import TaskDraft, ValidatedDraft, validate_draft
from .schedule_wake import in_scheduled_wake
from .telegram_group_capture import group_agent_admission
from .tool_execution import ToolHandlerResult
from .tool_handlers.schedule import schedule_from_args

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .tool_execution import NativeToolBinding, ToolExecutionContext

SWITCH = "TELEGRAM_GROUP_AGENT_SCHEDULE_TOOLS"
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
    _CREATE: {"kind": _KINDS, "mode": ("notify",), "deliver_to": ("group",)},
    _LIST: {"scope": ("mine",)},
    _UPDATE: {
        "action": ("pause", "resume", "edit"),
        "mode": ("notify",),
        "kind": _KINDS,
    },
}
_SCOPE = tuple[int, int, int]  # canonical member, room, Bot
_KEY = tuple[str, int, int]  # native Bot, room, member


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
    if args.get("mode") != "notify":
        raise ValueError(
            "Telegram 群仅支持原文提醒，请明确选择 mode=notify；不支持到点唤醒 Agent。"
        )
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
            mode="notify",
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


async def _prepare(
    name: str,
    args: dict[str, Any],
    db: Any,
    bot: Bot,
    scope: _SCOPE,
) -> tuple[str, dict[str, Any], tuple[Any, ...] | None]:
    args = args.copy()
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
    return await _write(pending, db, bot, event)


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
            text = f"{summary}\n要执行，请本人回复此预览并发送 /定时提醒 确认。"
            receipt = await adapter.send_guarded_group_agent_text(
                bot, chat_id=event.chat.id, text=text, before_attempt=permitted
            )
            if not receipt:
                return ToolHandlerResult({"proposed": False, "executed": False})
            now = time.monotonic()
            for key in [key for key, item in _pending.items() if item.expires <= now]:
                del _pending[key]
            _pending[_key(bot, event)] = _Proposal(
                scope, receipt, now + confirm_seconds(), name, normalized, previous
            )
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
