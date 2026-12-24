# ruff: noqa: TID252, PLR2004, E501
"""从本人记录提取、过滤、排序提议。判断只依赖输入快照，不读写外部状态。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..schedule import fmt, parse
from .feedback import muted_kinds, peek
from .policy import KIND_LABELS, OfferSettings

# 候选来源的阈值
REMINDER_PREP_HOURS = 3
COUNTDOWN_DAYS = 3
STALE_TODO_DAYS = 7
TODO_PILE = 6
THREAD_FRESH_DAYS = 3
TASK_FAILED_HOURS = 24
HANDOFF_WAIT_HOURS = 2
NOTES_DIGEST = 5
CHECKIN_FROM_HOUR = 18


def _day(raw: Any) -> datetime | None:
    try:
        return datetime.strptime(str(raw or "")[:10], "%Y-%m-%d")  # noqa: DTZ007
    except ValueError:
        return None


@dataclass(slots=True)
class Candidate:
    kind: str
    key: str
    what: str
    could_do: str
    score: int
    details: dict[str, Any] = field(default_factory=dict)

    def view(self, number: int | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kind": KIND_LABELS.get(self.kind, (self.kind, ""))[0],
            "what": self.what,
            "you_could": self.could_do,
        }
        if number is not None:
            data = {"n": number, **data}
        if self.details:
            data["details"] = dict(self.details)
        return data

    def admin_view(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "key": self.key,
            "what": self.what,
            "could_do": self.could_do,
            "score": self.score,
            "details": dict(self.details),
        }


def _short(text: Any, limit: int = 60) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _todo_candidates(record: dict[str, Any], now: datetime) -> list[Candidate]:
    today = now.date()
    pending = [t for t in record.get("todos", []) if not t.get("done")]
    found: list[Candidate] = []
    for item in pending:
        due = _day(item.get("due"))
        bonus = 10 if item.get("priority") == "high" else 0
        if due is not None and due.date() < today:
            late = (today - due.date()).days
            found.append(
                Candidate(
                    "todo_overdue",
                    f"todo:{item.get('id')}:overdue",
                    _short(item.get("content")),
                    "帮他拆成几小步、改个日期，或者现在一起把第一步做了",
                    80 + min(late, 5) * 2 + bonus,
                    {"due": item.get("due"), "days_late": late},
                )
            )
        elif due is not None and due.date() == today:
            found.append(
                Candidate(
                    "todo_today",
                    f"todo:{item.get('id')}:today",
                    _short(item.get("content")),
                    "帮他准备要用的东西、查资料，或者设个今天的提醒",
                    70 + bonus,
                    {"due": item.get("due")},
                )
            )
    stale = [
        t
        for t in pending
        if not t.get("due")
        and (parse(t.get("at")) or now) <= now - timedelta(days=STALE_TODO_DAYS)
    ]
    if stale:
        oldest = min(stale, key=lambda t: str(t.get("at") or ""))
        days = (now - (parse(oldest.get("at")) or now)).days
        found.append(
            Candidate(
                "todo_stale",
                f"todo:{oldest.get('id')}:stale",
                _short(oldest.get("content")),
                "问问还要不要做；要做就帮他拆小、定个日子，不做就帮他划掉",
                35 + min(days // 7, 3) * 3,
                {"added_days_ago": days},
            )
        )
    if len(pending) >= TODO_PILE:
        week = now.strftime("%G-W%V")
        found.append(
            Candidate(
                "todo_pile",
                f"todo_pile:{week}",
                f"他有 {len(pending)} 件待办没做完",
                "帮他排个先后、把过时的清掉",
                40 + min(len(pending) - TODO_PILE, 10),
                {"pending": len(pending)},
            )
        )
    hour = now.hour
    if 8 <= hour < 12 and len(pending) >= 3:
        found.append(
            Candidate(
                "day_plan",
                f"day_plan:{today.isoformat()}",
                f"今天还有 {len(pending)} 件待办",
                "帮他排一下今天先做哪几件",
                40,
                {"pending": len(pending)},
            )
        )
    weekday = now.weekday()
    if pending and ((weekday == 6 and hour >= 18) or (weekday == 0 and hour < 12)):
        found.append(
            Candidate(
                "weekly_plan",
                f"weekly_plan:{(now + timedelta(days=1 if weekday == 6 else 0)).strftime('%G-W%V')}",
                "新的一周",
                "帮他把这周要做的排一排",
                35,
                {"pending": len(pending)},
            )
        )
    return found


def _reminder_candidates(record: dict[str, Any], now: datetime) -> list[Candidate]:
    found: list[Candidate] = []
    horizon = now + timedelta(hours=REMINDER_PREP_HOURS)
    for item in record.get("reminders", []):
        if item.get("done") or item.get("paused") or item.get("retry"):
            continue
        if item.get("broken"):
            found.append(
                Candidate(
                    "reminder_broken",
                    f"rem:{item.get('id')}:broken",
                    _short(item.get("content")),
                    "帮他把这条提醒的时间重新设好",
                    55,
                    {"ref": f"p{item.get('id')}"},
                )
            )
            continue
        due = parse(item.get("due"))
        if due is None or not (now < due <= horizon):
            continue
        if str(item.get("mode") or "notify") != "notify":
            continue  # 到点替他去办的提醒会自己去办，不用再问
        found.append(
            Candidate(
                "reminder_prep",
                f"rem:{item.get('id')}:{item.get('due')}",
                _short(item.get("content")),
                "到点前先帮他准备好（查资料、列清单、写草稿）",
                55,
                {"due": item.get("due"), "ref": f"p{item.get('id')}"},
            )
        )
    since = fmt(now - timedelta(hours=24))
    seen_ids: set[str] = set()
    for row in (record.get("flags") or {}).get("reminder_log") or []:
        if not isinstance(row, dict) or str(row.get("at", "")) < since:
            continue
        rid = str(row.get("id"))
        # reminder_log 最新在前，修复或成功重试后不再追问旧故障。
        if rid in seen_ids:
            continue
        seen_ids.add(rid)
        if row.get("result") not in {"failed", "skipped_stale"} or any(
            c.key == f"rem:{rid}:broken" for c in found
        ):
            continue
        found.append(
            Candidate(
                "reminder_broken",
                f"rem:{rid}:failed:{str(row.get('at'))[:10]}",
                _short(row.get("content")),
                "这条提醒最近没发出去，问他要不要补上或改个时间",
                50,
                {"ref": f"p{rid}", "when": row.get("at")},
            )
        )
    return found


def _countdown_candidates(record: dict[str, Any], now: datetime) -> list[Candidate]:
    found: list[Candidate] = []
    for item in record.get("countdowns", []):
        if item.get("notify") is False:
            continue
        day = _day(item.get("date"))
        if day is None:
            continue
        days = (day.date() - now.date()).days
        if 1 <= days <= COUNTDOWN_DAYS:
            found.append(
                Candidate(
                    "countdown_near",
                    f"cd:{item.get('id')}:{item.get('date')}",
                    _short(item.get("title")),
                    "帮他提前准备（清单、攻略、礼物点子……看是什么事）",
                    50 + (COUNTDOWN_DAYS - days) * 5,
                    {"date": item.get("date"), "days_left": days},
                )
            )
    return found


def _thread_candidates(record: dict[str, Any], now: datetime) -> list[Candidate]:
    from ..memory import active_recap

    recap = active_recap(record, now)
    updated = parse(recap.get("updated_at"))
    if updated is None or now - updated > timedelta(days=THREAD_FRESH_DAYS):
        return []
    found = []
    for text in list(recap.get("open_threads") or [])[:3]:
        topic = _short(text, 40)
        if not topic:
            continue
        digest = hashlib.sha1(topic.encode()).hexdigest()[:10]
        found.append(
            Candidate(
                "open_thread",
                f"thread:{digest}",
                topic,
                "关心一句进展，问要不要帮忙（查资料、准备、提醒）",
                60,
                {"noted_at": recap.get("updated_at")},
            )
        )
    return found


def _task_candidates(record: dict[str, Any], now: datetime) -> list[Candidate]:
    found = []
    for task in record.get("tasks", []):
        # 汇报轮负责首次告知，不能绕开免打扰或把项目子任务当成独立的提议。
        status = task.get("status")
        if (
            task.get("project")
            or task.get("held")
            or task.get("reported_state") != status
        ):
            continue
        title = _short(task.get("title") or task.get("goal"))
        if status == "blocked":
            found.append(
                Candidate(
                    "task_blocked",
                    f"task:{task.get('id')}:blocked",
                    title,
                    "他回答了就能接着做完",
                    75,
                    {"question": _short(task.get("question"), 120)},
                )
            )
        elif status == "failed":
            finished = parse(task.get("finished_at"))
            if finished is None or now - finished > timedelta(hours=TASK_FAILED_HOURS):
                continue
            found.append(
                Candidate(
                    "task_failed",
                    f"task:{task.get('id')}:failed",
                    title,
                    "换个办法再试一次",
                    65,
                    {"reason": _short(task.get("error"), 80)},
                )
            )
    return found


def _mood_candidates(record: dict[str, Any], now: datetime) -> list[Candidate]:
    since = fmt(now - timedelta(days=3))
    until = fmt(now)
    recent = [
        m for m in record.get("moods", []) if since <= str(m.get("at", "")) <= until
    ][-3:]
    if not recent:
        return []
    try:
        scores = [int(m.get("score", 3)) for m in recent]
    except (TypeError, ValueError):
        return []
    # 以本人最近一次记录为准。新记录已好转就不再追问，旧记录不会因跨日变成新话题。
    if scores[-1] > 2 or sum(scores) > 2 * len(scores):
        return []
    return [
        Candidate(
            "mood_care",
            f"mood:{str(recent[-1]['at'])[:10]}",
            "他最近记录过心情低落",
            "可以轻声问要不要聊聊，不引用日记、打分或推断他现在的心情",
            50,
        )
    ]


def _notes_candidates(record: dict[str, Any], now: datetime) -> list[Candidate]:
    since = fmt(now - timedelta(days=7))
    recent = [n for n in record.get("notes", []) if str(n.get("at", "")) >= since]
    if len(recent) < NOTES_DIGEST:
        return []
    return [
        Candidate(
            "notes_digest",
            f"notes:{now.strftime('%G-W%V')}",
            f"这周记了 {len(recent)} 条笔记",
            "帮他整理成一份摘要或清单",
            30 + min(len(recent) - NOTES_DIGEST, 10),
            {"count": len(recent)},
        )
    ]


def collect_candidates(
    record: dict[str, Any],
    now: datetime,
    *,
    unchecked_groups: int = 0,
    handoffs: list[dict[str, Any]] | None = None,
) -> list[Candidate]:
    """他的个人数据里所有可以拿来问的事（未过滤、未排序）。"""

    found: list[Candidate] = []
    found += _task_candidates(record, now)
    found += _todo_candidates(record, now)
    found += _thread_candidates(record, now)
    found += _reminder_candidates(record, now)
    found += _countdown_candidates(record, now)
    found += _mood_candidates(record, now)
    found += _notes_candidates(record, now)
    for item in handoffs or []:
        created = parse(item.get("created"))
        if created is None or now - created < timedelta(hours=HANDOFF_WAIT_HOURS):
            continue
        found.append(
            Candidate(
                "handoff_open",
                f"handoff:{item.get('id')}",
                _short(item.get("topic")),
                f"在「{_short(item.get('group_name'), 20)}」里答应私聊接着办的事，问问还要不要接着做",
                60,
                {"group": _short(item.get("group_name"), 20)},
            )
        )
    if (
        unchecked_groups > 0
        and now.hour >= CHECKIN_FROM_HOUR
        and not (record.get("prefs") or {}).get("checkin_nudge")
    ):
        found.append(
            Candidate(
                "checkin",
                f"checkin:{now.date().isoformat()}",
                f"今天还有 {unchecked_groups} 个群没签到",
                "帮他一键签了",
                45,
                {"groups": unchecked_groups},
            )
        )
    return found


def _kind_order(kind: str) -> int:
    kinds = list(KIND_LABELS)
    return kinds.index(kind) if kind in kinds else len(kinds)


def filter_candidates(
    record: dict[str, Any],
    candidates: list[Candidate],
    settings: OfferSettings,
    now: datetime,
) -> tuple[list[Candidate], list[dict[str, Any]]]:
    """去掉关着的种类、他静音的种类、冷却中的事、分数不够的；返回（可问的, 被筛掉的及原因）。"""

    data = peek(record)
    muted = muted_kinds(record, now)
    cooldown = timedelta(hours=int(settings.item_cooldown_hours))
    kept: list[Candidate] = []
    dropped: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for item in candidates:
        reason = ""
        last = parse(data["seen"].get(item.key))
        if item.kind == "todo_overdue":
            # 日期跨过零点时，仍然是昨天问过的同一件事。
            today = parse(
                data["seen"].get(item.key.removesuffix(":overdue") + ":today")
            )
            if today is not None and (last is None or today > last):
                last = today
        if item.key in seen_keys:
            reason = "duplicate"
        elif not settings.kind_on(item.kind):
            reason = "kind_off"
        elif item.kind in muted:
            reason = "muted"
        elif last is not None and (item.kind == "mood_care" or now - last < cooldown):
            reason = "cooldown"
        elif item.score < int(settings.min_score):
            reason = "low_score"
        seen_keys.add(item.key)
        if reason:
            dropped.append({**item.admin_view(), "dropped": reason})
        else:
            kept.append(item)
    kept.sort(key=lambda c: (-c.score, _kind_order(c.kind), c.key))
    dropped.extend(
        {**item.admin_view(), "dropped": "limit"}
        for item in kept[settings.max_candidates :]
    )
    return kept[: settings.max_candidates], dropped
