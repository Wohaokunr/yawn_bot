"""调度器与各平台共享的执行快照、已绑定的投递操作和回执。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .store import clip
from .wake import ScheduledWake

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from .policy import ScheduleSettings


RESULT_SPOKE = "spoke"
RESULT_SENT = "sent"
RESULT_SILENT = "silent"
RESULT_FAILED = "failed"
RESULT_UNKNOWN = "delivery_unknown"
RESULT_SKIPPED_MISSED = "skipped_missed"
RESULT_SKIPPED_QUIET = "skipped_quiet"
RESULT_SKIPPED_QUOTA = "skipped_quota"
RESULT_SKIPPED_DISABLED = "skipped_disabled"
RESULT_SKIPPED_CLOSED = "skipped_closed"
RESULT_SKIPPED_OFFLINE = "skipped_offline"
RESULT_CREATOR_LEFT = "creator_left"
RESULT_DEFERRED = "deferred_quiet"
# 计入“成功执行一次”的结果：消耗运行次数、清零失败计数。
RAN_RESULTS = frozenset({RESULT_SPOKE, RESULT_SENT, RESULT_SILENT, RESULT_UNKNOWN})
SKIPPED_RESULTS = frozenset(
    {
        RESULT_SKIPPED_MISSED,
        RESULT_SKIPPED_QUIET,
        RESULT_SKIPPED_QUOTA,
        RESULT_SKIPPED_DISABLED,
        RESULT_SKIPPED_CLOSED,
        RESULT_SKIPPED_OFFLINE,
    }
)
RESULT_LABELS = {
    RESULT_SPOKE: "已执行并发言",
    RESULT_SENT: "已发送提醒",
    RESULT_SILENT: "已执行（没有发言）",
    RESULT_FAILED: "执行失败",
    RESULT_UNKNOWN: "发送结果未知",
    RESULT_SKIPPED_MISSED: "错过时间已跳过",
    RESULT_SKIPPED_QUIET: "免打扰时段跳过",
    RESULT_SKIPPED_QUOTA: "今日次数用完跳过",
    RESULT_SKIPPED_DISABLED: "群 Agent 关闭跳过",
    RESULT_SKIPPED_CLOSED: "定时任务未开放跳过",
    RESULT_SKIPPED_OFFLINE: "机器人不在线跳过",
    RESULT_CREATOR_LEFT: "设任务的人已不在群里",
    RESULT_DEFERRED: "免打扰时段推迟",
}


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    """提交前从 ORM 行里取出的执行所需字段（避免 commit 后读过期属性）。"""

    task_id: int
    group_id: int
    bot_id: int | None
    creator_user_id: int
    creator_name: str
    title: str
    instruction: str
    mode: str
    mention_creator: bool
    run_number: int
    max_runs: int | None
    description: str
    created_at: datetime | None
    previous_output: str
    planned_at: datetime
    late_minutes: int
    once: bool
    requires_lease: bool = False
    revision: int = 0
    lease_until: datetime | None = None
    source_kind: str = "agent"
    mention_all: bool = False
    mention_user_ids: tuple[int, ...] = ()
    confirmed_read: str | None = None
    confirmed_read_fingerprint: str | None = None


@dataclass(slots=True)
class RunOutcome:
    result: str
    preview: str = ""
    error: str = ""
    trace_id: str | None = None
    duration_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class ScheduleRoute:
    """投递操作只捕获已选定的 Bot 和平台地址，不能捕获会过期的 ORM 行。"""

    deliver: Callable[[RunSnapshot, ScheduleSettings], Awaitable[RunOutcome]]
    confirmed_read: str | None = None
    confirmed_read_fingerprint: str | None = None


def wake_from_snapshot(
    snapshot: RunSnapshot, *, mention_all_announced: bool = False
) -> ScheduledWake:
    """Construct the same wake facts for both transport ports."""
    return ScheduledWake(
        group_id=snapshot.group_id,
        task_id=snapshot.task_id,
        title=snapshot.title,
        creator_user_id=snapshot.creator_user_id,
        creator_name=snapshot.creator_name,
        planned_at=snapshot.planned_at,
        run_number=snapshot.run_number,
        max_runs=snapshot.max_runs,
        schedule=snapshot.description,
        created_at=snapshot.created_at,
        late_minutes=snapshot.late_minutes,
        previous_output=clip(snapshot.previous_output, 160),
        mention_creator=snapshot.mention_creator,
        source_kind=snapshot.source_kind,
        mention_user_ids=snapshot.mention_user_ids,
        mention_all_announced=mention_all_announced,
    )
