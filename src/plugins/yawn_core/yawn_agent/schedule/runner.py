# ruff: noqa: E501, C901, TID252, PLR0913, PLR0917, PERF203, PLR0912
"""群任务调度。领取租约，判断是否到期，执行前推进规则，按回执记账。

平台适配器在提交前绑定目标，提交后只接收不可依赖 ORM 会话的执行快照。
同群串行，不同群有界并发。手动执行复用同一份快照，不推进规则。
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from nonebot import get_driver, logger
from nonebot_plugin_apscheduler import scheduler
from nonebot_plugin_orm import get_session

from ...data_models.bot_group import BotGroup
from ...data_models.group_agent_config import GroupAgentConfig
from ..adapters.registry import ADAPTERS, AgentAdapter
from ..context.models import now_beijing
from ..runtime.config_store import agent_runtime_enabled
from ..runtime.log import dbg, dbg_exc
from .execution import (
    RAN_RESULTS,
    RESULT_CREATOR_LEFT,
    RESULT_DEFERRED,
    RESULT_FAILED,
    RESULT_LABELS,
    RESULT_SKIPPED_CLOSED,
    RESULT_SKIPPED_DISABLED,
    RESULT_SKIPPED_MISSED,
    RESULT_SKIPPED_OFFLINE,
    RESULT_SKIPPED_QUIET,
    RESULT_SKIPPED_QUOTA,
    SKIPPED_RESULTS,
    RunOutcome,
    RunSnapshot,
    ScheduleRoute,
)
from .policy import (
    ScheduleSettings,
    group_runs_today,
    load_settings,
    record_run_usage,
)
from .spec import format_datetime
from .store import (
    STATUS_ACTIVE,
    STATUS_COMPLETED,
    ScheduleUnavailableError,
    claim_due,
    clip,
    following_run,
    get_task,
    pause_task,
    push_history,
    remaining_runs,
    task_mentions,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ...data_models.agent_scheduled_task import AgentScheduledTask


JOB_ID = "yawn_core_agent:schedule"
TICK_SECONDS = 20
CLAIM_LIMIT = 12
# 单次任务失败后的重试间隔（分钟）；循环任务等下一次自然触发。
RETRY_BACKOFF_MINUTES = (2, 5, 15)


@dataclass(frozen=True, slots=True)
class DuePlan:
    """一次到期的处理方案（纯计算结果）。"""

    action: str  # run / skip / defer
    planned_at: datetime
    next_run_at: datetime | None
    late_minutes: int = 0
    result: str = ""


def _quiet_end(settings: ScheduleSettings, now: datetime) -> datetime:
    hour, minute = (int(part) for part in settings.quiet_end.split(":"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def plan_due(task: Any, settings: ScheduleSettings, now: datetime) -> DuePlan:
    """决定一条到期任务这次怎么处理，并算出下一次时间。

    - 迟到不超过宽限：按时执行，下一次从计划时间往后算（不漂移）；
    - 迟到超过宽限：``run_once`` 且在补跑窗口内就补跑一次，否则跳过；两种情况
      下一次都从“现在”往后算，错过的中间几次不会被连环补发；
    - 落在免打扰时段：推迟到时段结束（同一次只推迟一回）或跳过。
    """

    planned = task.next_run_at or now
    late = max((now - planned).total_seconds() / 60, 0.0)
    late_minutes = int(late)
    on_time = late <= settings.misfire_grace_minutes
    after = planned if on_time else now
    if not on_time:
        catch_up = settings.missed_policy == "run_once" and late <= settings.catch_up_max_hours * 60
        if not catch_up:
            return DuePlan("skip", planned, following_run(task, now), late_minutes, RESULT_SKIPPED_MISSED)
    if settings.in_quiet_hours(now.strftime("%H:%M")):
        if settings.quiet_policy == "defer":
            deferred = _quiet_end(settings, now)
            upcoming_run = following_run(task, now)
            # 推迟到时段结束；如果下一次本来就更早（高频任务），直接跳过这次。
            if upcoming_run is None or deferred < upcoming_run:
                return DuePlan("defer", planned, deferred, late_minutes, RESULT_DEFERRED)
        return DuePlan("skip", planned, following_run(task, now), late_minutes, RESULT_SKIPPED_QUIET)
    left = remaining_runs(task)
    if left is not None and left <= 1:
        next_run = None
    else:
        next_run = following_run(task, after)
        if next_run is not None and next_run <= now:
            next_run = following_run(task, now)
    return DuePlan("run", planned, next_run, late_minutes if not on_time else 0)


def _schedule_adapter(source: str) -> AgentAdapter | None:
    return next((a for a in ADAPTERS if source in a.schedule_sources), None)


async def _bind(
    session: AsyncSession, task: AgentScheduledTask, adapter: AgentAdapter, planned_at: datetime, late_minutes: int
) -> tuple[RunSnapshot, ScheduleRoute] | None:
    if adapter.resolve_schedule is None:
        return None
    group = await session.get(BotGroup, int(task.group_id))
    if group is not None and group.platform != adapter.platform.value:
        return None
    route = await adapter.resolve_schedule(session, group, task)
    if route is None:
        return None
    mention_all, members = task_mentions(task)
    return RunSnapshot(
        task_id=int(task.id),
        group_id=int(task.group_id),
        bot_id=int(task.bot_id) if task.bot_id else None,
        creator_user_id=int(task.creator_user_id),
        creator_name=str(task.creator_name or ""),
        title=str(task.title or ""),
        instruction=str(task.instruction or ""),
        mode=str(task.mode or "agent"),
        mention_creator=bool(task.mention_creator),
        mention_all=mention_all,
        mention_user_ids=tuple(members),
        run_number=int(task.run_count or 0) + 1,
        max_runs=int(task.max_runs) if task.max_runs and task.schedule_kind != "once" else None,
        description=str(task.description or ""),
        created_at=task.created_at,
        previous_output=str(task.last_output or ""),
        planned_at=planned_at,
        late_minutes=late_minutes,
        once=task.schedule_kind == "once",
        revision=int(task.revision or 0),
        lease_until=task.lease_until,
        source_kind=str(task.source_kind or "agent"),
        confirmed_read=route.confirmed_read,
        confirmed_read_fingerprint=route.confirmed_read_fingerprint,
        requires_lease=adapter.requires_lease,
    ), route


async def _prepare(
    task_id: int, settings: ScheduleSettings, now: datetime, *, force: bool
) -> tuple[RunSnapshot, ScheduleRoute] | None:
    async with get_session() as session:
        task = await get_task(session, task_id)
        if task is None:
            return None
        adapter = _schedule_adapter(task.source_kind)
        if force:
            if adapter is None or adapter.requires_lease:
                return None
            return await _bind(session, task, adapter, now.replace(second=0, microsecond=0), 0)
        return await _prepare_due(session, task, adapter, settings, now)


async def _prepare_due(
    session: AsyncSession, task: AgentScheduledTask, adapter: AgentAdapter | None,
    settings: ScheduleSettings, now: datetime,
) -> tuple[RunSnapshot, ScheduleRoute] | None:
    if task.status != STATUS_ACTIVE:
        task.lease_until = None
        await session.commit()
        return None
    if adapter and adapter.requires_lease and (
        task.lease_until is None or task.lease_until <= now
    ):
        return None
    plan = plan_due(task, settings, now)
    task_id = task.id
    group_id = int(task.group_id)
    skip_result: str | None = None
    if plan.action == "skip":
        skip_result = plan.result
    elif not settings.enabled or not settings.group_open(group_id):
        skip_result = RESULT_SKIPPED_CLOSED
    elif plan.action == "run" and group_runs_today(group_id) >= settings.group_daily_runs:
        skip_result = RESULT_SKIPPED_QUOTA
    elif plan.action == "run":
        config = await session.get(GroupAgentConfig, group_id)
        if config is None or not await agent_runtime_enabled(session, group_id, config=config):
            skip_result = RESULT_SKIPPED_DISABLED
    # 定时任务未开放时不能借“推迟”绕过去，照常记跳过。
    if plan.action == "defer" and skip_result is None:
        task.next_run_at = plan.next_run_at
        task.lease_until = None
        task.status_reason = f"免打扰时段，推迟到 {format_datetime(plan.next_run_at or now)}"
        push_history(
            task,
            {"at": format_datetime(now), "planned": format_datetime(plan.planned_at), "result": RESULT_DEFERRED},
            limit=settings.history_limit,
        )
        await session.commit()
        record_run_usage(group_id, RESULT_DEFERRED, counts=False)
        return None
    bound = None
    if skip_result is None and adapter is not None:
        bound = await _bind(session, task, adapter, plan.planned_at, plan.late_minutes)
    if bound is None:
        skip_result = skip_result or RESULT_SKIPPED_OFFLINE
        next_run = plan.next_run_at if plan.action == "skip" else following_run(task, now)
        _finish_skip(task, skip_result, plan, next_run, now, settings)
        await session.commit()
        record_run_usage(group_id, skip_result, counts=False)
        dbg(f"群 {group_id} 定时任务 {task_id} 跳过: {skip_result}")
        return None
    # 先推进下一次再投递，避免执行中重启导致重复触发。
    task.next_run_at = plan.next_run_at
    await session.commit()
    return bound


def _finish_skip(task: Any, result: str, plan: DuePlan, next_run: datetime | None, now: datetime, settings: ScheduleSettings) -> None:
    task.skip_count = int(task.skip_count or 0) + 1
    task.last_result = result
    task.lease_until = None
    task.next_run_at = next_run
    task.status_reason = RESULT_LABELS.get(result, result)
    if next_run is None:
        task.status = STATUS_COMPLETED
        task.status_reason = f"{RESULT_LABELS.get(result, result)}，之后没有下一次了"
    push_history(
        task,
        {
            "at": format_datetime(now),
            "planned": format_datetime(plan.planned_at),
            "result": result,
            **({"late": plan.late_minutes} if plan.late_minutes else {}),
        },
        limit=settings.history_limit,
    )
    task.updated_at = now
    task.revision = int(task.revision or 0) + 1


async def _record(  # noqa: PLR0915 - shared history and outcome transitions
    snapshot: RunSnapshot, outcome: RunOutcome, settings: ScheduleSettings,
) -> None:
    now = now_beijing()
    async with get_session() as session:
        task = await get_task(session, snapshot.task_id)
        if task is None:
            return
        guarded = snapshot.requires_lease
        if guarded and (
            task.revision != snapshot.revision or task.lease_until != snapshot.lease_until
        ):
            return
        ran = outcome.result in RAN_RESULTS
        task.last_run_at = now
        task.last_result = outcome.result
        task.last_error = outcome.error[:240]
        task.lease_until = None
        if outcome.preview:
            task.last_output = outcome.preview[:300]
        if outcome.trace_id:
            task.last_trace_id = outcome.trace_id
        if ran:
            task.run_count = int(task.run_count or 0) + 1
            task.failure_count = 0
            if task.status == STATUS_ACTIVE:
                task.status_reason = ""
        elif guarded and outcome.result in SKIPPED_RESULTS:
            task.skip_count = int(task.skip_count or 0) + 1
        elif outcome.result == RESULT_CREATOR_LEFT:
            pause_task(task, now=now, reason="设任务的人已经不在群里，已自动暂停")
        else:
            task.failure_count = int(task.failure_count or 0) + 1
            if task.failure_count >= settings.max_consecutive_failures:
                pause_task(task, now=now, reason=f"连续失败 {task.failure_count} 次，已自动暂停")
            elif task.status == STATUS_ACTIVE:
                backoff = RETRY_BACKOFF_MINUTES[min(task.failure_count, len(RETRY_BACKOFF_MINUTES)) - 1]
                retry_at = now + timedelta(minutes=backoff)
                # 下一次本来就很近（循环任务）就不额外重试，免得挤在一起。
                if task.next_run_at is None or task.next_run_at > retry_at + timedelta(minutes=backoff):
                    task.next_run_at = retry_at
                    task.status_reason = f"执行失败，{backoff} 分钟后重试"
        if task.status == STATUS_ACTIVE and task.next_run_at is None:
            task.status = STATUS_COMPLETED
            if guarded and outcome.result in SKIPPED_RESULTS:
                task.status_reason = RESULT_LABELS[outcome.result]
            else:
                task.status_reason = "已按规则执行完毕" if ran else "执行失败且没有下一次了"
        push_history(
            task,
            {
                "at": format_datetime(now),
                "planned": format_datetime(snapshot.planned_at),
                "result": outcome.result,
                "ms": round(outcome.duration_ms),
                **({"late": snapshot.late_minutes} if snapshot.late_minutes else {}),
                **({"preview": clip(outcome.preview, 160)} if outcome.preview else {}),
                **({"error": clip(outcome.error, 160)} if outcome.error else {}),
                **({"trace": outcome.trace_id} if outcome.trace_id else {}),
            },
            limit=settings.history_limit,
        )
        task.updated_at = now
        task.revision = int(task.revision or 0) + 1
        auto_paused = task.status == "paused" and not ran
        pause_reason = str(task.status_reason or "")
        await session.commit()
    record_run_usage(snapshot.group_id, outcome.result, counts=outcome.result in RAN_RESULTS or outcome.result == RESULT_FAILED)
    if auto_paused and not guarded:
        # 自动暂停（连续失败/设任务的人退群）：私聊告诉设任务的人一声（策略可关，只对好友）。
        from .hub import notify_creator_paused

        reason = "设任务的人已经不在群里，已自动暂停" if outcome.result == RESULT_CREATOR_LEFT else (pause_reason or "已自动暂停")
        if outcome.result != RESULT_CREATOR_LEFT:
            await notify_creator_paused(snapshot.group_id, snapshot.task_id, snapshot.title, snapshot.creator_user_id, reason.replace("已自动暂停", "被自动暂停了"))


async def execute_task(task_id: int, *, now: datetime | None = None, force: bool = False) -> RunOutcome | None:
    """执行一条已领取（或 WebUI 手动触发）的任务；返回结果，没执行时返回 None。

    ``force`` 用于 WebUI“立即执行一次”：不看到期时间、不推进规则。
    """

    settings = load_settings()
    bound = await _prepare(task_id, settings, now or now_beijing(), force=force)
    if bound is None:
        return None
    snapshot, route = bound
    started = time.monotonic()
    try:
        outcome = await route.deliver(snapshot, settings)
    except asyncio.TimeoutError:
        outcome = RunOutcome(RESULT_FAILED, error=f"执行超过 {settings.run_timeout_seconds} 秒")
    except Exception as exc:  # noqa: BLE001 - 通道异常可能携带凭据或消息原文
        logger.warning("Agent 定时任务 {} 执行失败: {}", task_id, type(exc).__name__)
        outcome = RunOutcome(RESULT_FAILED, error=f"{type(exc).__name__}: 定时任务投递异常")
    outcome.duration_ms = (time.monotonic() - started) * 1000
    try:
        await _record(snapshot, outcome, settings)
    except Exception:  # noqa: BLE001
        dbg_exc(f"定时任务 {task_id} 结果写回失败")
    dbg(
        f"群 {snapshot.group_id} 定时任务 {task_id} 第 {snapshot.run_number} 次: "
        f"{outcome.result} {outcome.duration_ms:.0f}ms {outcome.error[:80]}"
    )
    return outcome


async def run_due_tasks(*, now: datetime | None = None) -> int:
    """调度入口：领取并执行到期任务，返回执行（含跳过）的任务数。"""

    settings = load_settings()
    current = now or now_beijing()
    try:
        async with get_session() as session:
            claimed = await claim_due(session, now=current, limit=CLAIM_LIMIT)
    except ScheduleUnavailableError:
        return 0
    if not claimed:
        return 0
    by_group: dict[int, list[int]] = defaultdict(list)
    async with get_session() as session:
        for task_id in claimed:
            task = await get_task(session, task_id)
            if task is not None:
                by_group[int(task.group_id)].append(task_id)
    limiter = asyncio.Semaphore(settings.concurrency)

    async def _run_group(task_ids: list[int]) -> None:
        async with limiter:
            for task_id in task_ids:
                try:
                    await execute_task(task_id, now=current)
                except Exception:  # noqa: BLE001
                    logger.exception("Agent 定时任务调度失败: %s", task_id)

    await asyncio.gather(*(_run_group(ids) for ids in by_group.values()))
    return len(claimed)


async def _tick() -> None:
    try:
        await run_due_tasks()
    except Exception:  # noqa: BLE001
        logger.exception("Agent 定时任务 tick 失败")


@get_driver().on_startup
async def _register_job() -> None:
    if scheduler.get_job(JOB_ID) is None:
        scheduler.add_job(
            _tick,
            "interval",
            seconds=TICK_SECONDS,
            id=JOB_ID,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=TICK_SECONDS,
        )
        dbg(f"已注册定时任务 {JOB_ID}(每 {TICK_SECONDS} 秒扫描 Agent 定时任务)")


__all__ = [
    "JOB_ID",
    "RAN_RESULTS",
    "RESULT_LABELS",
    "SKIPPED_RESULTS",
    "DuePlan",
    "RunOutcome",
    "execute_task",
    "plan_due",
    "run_due_tasks",
]
