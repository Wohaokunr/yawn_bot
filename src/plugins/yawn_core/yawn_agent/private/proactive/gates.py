# ruff: noqa: TID252, PLR0913
"""主动消息可用性与提议节奏。相同规则用于调度、管理预览与发送前复核。"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.private_chat_bridge import (
    private_agent_config,
    private_turn_lock,
)

from .. import turn_taking as private_turn_taking
from ..organizer import in_quiet_hours
from ..schedule import fmt, parse
from .feedback import (
    interval_hours,
    last_attempt_at,
    peek,
    sent_today,
    unanswered,
    user_enabled,
)
from .policy import REASON_LABELS, OfferSettings

if TYPE_CHECKING:
    from collections.abc import Callable


def clock_from(now: datetime) -> Callable[[], datetime]:
    """调度可能跨越免打扰边界，发送时计入本次扫描和生成已用的时间。"""
    started = time.monotonic()
    return lambda: now + timedelta(seconds=time.monotonic() - started)


def agent_on() -> bool:
    return (
        private_agent_config.private_agent_enabled
        and private_agent_config.private_agent_proactive
    )


def env_on() -> bool:
    return private_agent_config.private_agent_offers


def qq_busy(user_id: int) -> bool:
    return (
        private_turn_lock(user_id).busy()
        or private_turn_taking.waiting(user_id)
        or private_turn_taking.pending(user_id) > 0
    )


def jitter_minutes(user_id: int, anchor: datetime | None, spread: int) -> int:
    """按人、按锚点固定的偏移：同一段等待里每次算都一样，不会忽前忽后。"""

    if spread <= 0:
        return 0
    seed = f"{int(user_id)}:{fmt(anchor) if anchor else '-'}"
    return hashlib.sha256(seed.encode()).digest()[0] % (spread + 1)


@dataclass(slots=True)
class Facts:
    """门槛要用、但不在个人数据里的事实（调度器每次现查）。"""

    last_user_at: datetime | None = None
    last_bot_at: datetime | None = None
    friend: bool | None = None
    paused: bool = False
    busy: bool = False
    # 好感等级还没解锁“主动提议”（affinity_policy 的 offers 解锁项）
    affinity_locked: bool = False
    # 个人间隔优先于好感等级调整。
    interval_factor: float = 1.0

    @property
    def last_chat_at(self) -> datetime | None:
        moments = [m for m in (self.last_user_at, self.last_bot_at) if m is not None]
        return max(moments) if moments else None


@dataclass(slots=True)
class Gate:
    reason: str
    next_at: datetime | None = None
    unanswered: int = 0
    interval_hours: float = 0.0
    today: int = 0

    @property
    def ok(self) -> bool:
        return self.reason == "ok"

    def view(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "reason": self.reason,
            "label": REASON_LABELS.get(self.reason, self.reason),
            "unanswered": self.unanswered,
            "interval_hours": round(self.interval_hours, 2),
            "today": self.today,
        }
        if self.next_at is not None:
            data["next_at"] = fmt(self.next_at)
        return data


def _clock_end(now: datetime, end: str) -> datetime:
    hour, minute = (int(x) for x in end.split(":"))
    moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return moment if moment > now else moment + timedelta(days=1)


def next_due(
    record: dict[str, Any], settings: OfferSettings, facts: Facts, user_id: int
) -> tuple[datetime | None, int, float]:
    """下一次可以问的时刻（没聊过返回 None）、没回次数、本次用的间隔（小时）。"""

    data = peek(record)
    last = last_attempt_at(data)
    moments = [m for m in (last, facts.last_chat_at) if m is not None]
    if not moments:
        return None, 0, interval_hours(record, settings)
    anchor = max(moments)
    missed = unanswered(data, facts.last_user_at)
    base = interval_hours(record, settings)
    if data["prefs"].get("interval_hours") is None and facts.interval_factor > 0:
        base = max(
            base * float(facts.interval_factor), float(settings.user_min_interval_hours)
        )
    hours = base * (float(settings.backoff_factor) ** missed)
    hours = min(hours, max(float(settings.max_backoff_hours), base))
    due = anchor + timedelta(
        hours=hours,
        minutes=jitter_minutes(user_id, anchor, int(settings.jitter_minutes)),
    )
    return due, missed, hours


def contact_block(
    prefs: dict[str, Any], now: datetime, *, paused: bool, busy: bool
) -> Gate | None:
    """个人主动消息开关约束所有自发消息，不影响用户委托的到点提醒。"""
    if prefs.get("proactive") is False:
        return Gate("proactive_off")
    if paused:
        return Gate("paused")
    if in_quiet_hours(prefs, now):
        return Gate("dnd", _clock_end(now, str(prefs["quiet_end"])))
    if busy:
        return Gate("busy")
    return None


def latest_notice(record: dict[str, Any]) -> datetime | None:
    """问候按领用时间，委托提醒按最近成功的回执。没有会话历史也能避免紧接着提议。"""
    flags = record.get("flags") or {}
    times = [parse(flags.get("last_greeting_at"))]
    for row in flags.get("reminder_log") or []:
        if isinstance(row, dict) and row.get("result") in {"sent", "done", "fallback"}:
            times.append(parse(row.get("at")))
            break
    return max((at for at in times if at is not None), default=None)


def preflight(  # noqa: PLR0911
    record: dict[str, Any],
    settings: OfferSettings,
    now: datetime,
    user_id: int,
    *,
    paused: bool,
    busy: bool,
    force: bool = False,
) -> Gate | None:
    """只用本地状态排除不合适的时机。间隔必须等好感系数和真实聊天时间都齐了再算。"""
    if not settings.enabled:
        return Gate("policy_off")
    blocked = settings.user_open(user_id)
    if blocked:
        return Gate(blocked)
    contact = contact_block(record.get("prefs") or {}, now, paused=paused, busy=busy)
    if contact:
        return contact
    if not user_enabled(record, settings):
        return Gate("user_off")
    data = peek(record)
    snooze = parse(data["prefs"].get("snooze_until"))
    if snooze is not None and snooze > now:
        return Gate("snoozed", snooze)
    if settings.in_quiet_hours(f"{now:%H:%M}"):
        return Gate("quiet", _clock_end(now, settings.quiet_end))
    notice = latest_notice(record)
    if notice and now < notice + timedelta(minutes=settings.min_idle_minutes):
        return Gate(
            "recent_notice", notice + timedelta(minutes=settings.min_idle_minutes)
        )
    retry = parse(data.get("retry_at"))
    if retry is not None and retry > now:
        return Gate("backoff", retry)
    if not force and sent_today(data, now) >= settings.daily_max:
        tomorrow = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return Gate("daily_cap", tomorrow)
    return None


def evaluate_gate(  # noqa: C901
    record: dict[str, Any],
    settings: OfferSettings,
    facts: Facts,
    now: datetime,
    user_id: int,
    *,
    env_on: bool = True,
    agent_on: bool = True,
    force: bool = False,
) -> Gate:
    """手动试跑只豁免间隔、未回复上限和日上限。"""
    if not env_on:
        return Gate("env_off")
    if not agent_on:
        return Gate("agent_off")
    gate = preflight(
        record,
        settings,
        now,
        user_id,
        paused=facts.paused,
        busy=facts.busy,
        force=force,
    )
    if gate is None:
        if facts.affinity_locked:
            gate = Gate("affinity_level")
        elif settings.only_friends and facts.friend is not True:
            gate = Gate("not_friend" if facts.friend is False else "friend_unknown")
        elif facts.last_user_at is None:
            gate = Gate("no_history")
        elif now - facts.last_user_at > timedelta(days=settings.active_within_days):
            gate = Gate("inactive")
    due, missed, hours = next_due(record, settings, facts, user_id)
    if gate is None:
        last_chat = facts.last_chat_at
        idle = timedelta(minutes=settings.min_idle_minutes)
        if last_chat is not None and now < last_chat + idle:
            gate = Gate("chatting", last_chat + idle)
        elif not force and missed >= settings.max_unanswered:
            gate = Gate("unanswered")
        elif not force and due is not None and due > now:
            gate = Gate("not_due", due)
        else:
            gate = Gate("ok")
    gate.interval_hours = hours
    gate.unanswered = missed
    gate.today = sent_today(peek(record), now)
    return gate
