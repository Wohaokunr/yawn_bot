# ruff: noqa: TID252
"""日历问候和好感来信。先预览、查询，领用前检查最新偏好，最后只发一条。"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from src.plugins.yawn_core.checkin_service import checkin_overview
from src.plugins.yawn_core.private_chat_bridge import auto_paused

from ...runtime.log import dbg_exc
from .. import store
from .. import turn_taking as turns
from ..schedule import fmt, parse
from .gates import agent_on, clock_from, contact_block, latest_notice, qq_busy

GREETING_WINDOW = timedelta(hours=2)
DAY_EVENT_HOUR = 9
# 同一分钟的日历消息已合并，后来的可选消息还要给前一条留出阅读时间。
NOTICE_GAP = timedelta(minutes=5)

CheckinProbe = Callable[[int, datetime], Awaitable[int]]

_MORNING = (
    "早安{name}~新的一天也要元气满满哦",
    "{name}早上好！记得吃早饭~",
    "早呀{name}，今天也一起加油吧",
    "{name}，起床啦~今天天气怎么样？",
)


def _pick(options: tuple[str, ...], user_id: int, day: str) -> str:
    digest = hashlib.sha256(f"{user_id}:{day}".encode()).digest()
    return options[digest[0] % len(options)]


def _name(prefs: dict[str, Any]) -> str:
    return str(prefs.get("call_me") or "")


def _clock_reached(clock: str | None, now: datetime) -> bool:
    if not clock:
        return False
    hour, minute = (int(x) for x in clock.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return target <= now < target + GREETING_WINDOW


def _voice(record: dict[str, Any], text: str) -> str:
    """主动问候带上他私聊人设的自称和口癖（提醒内容是他自己写的，不改）。"""

    try:
        from ..persona import personalize_greeting

        return personalize_greeting(record, text)
    except Exception:  # noqa: BLE001
        return text


@dataclass(slots=True)
class GreetingPlan:
    texts: list[str] = field(default_factory=list)
    checkin: bool = False
    marks: dict[str, Any] = field(default_factory=dict)

    def claim(
        self, flags: dict[str, Any], now: datetime, missing: int | None
    ) -> list[str]:
        """先领用再发送。不确定签到状态时，保留这项下次再查。"""
        lines = list(self.texts)
        flags.update(self.marks)
        if self.checkin and missing is not None:
            flags["nudge_day"] = now.date().isoformat()
            if missing:
                lines.append(checkin_nudge_text(missing))
        if lines:
            flags["last_greeting_at"] = fmt(now)
        return lines


def plan_greetings(
    user_id: int,
    record: dict[str, Any],
    now: datetime,
) -> GreetingPlan:
    """只预览，不消耗任何标记。签到查询由平台处理。"""
    prefs = record.get("prefs") or {}
    plan = GreetingPlan()
    if contact_block(prefs, now, paused=False, busy=False):
        return plan
    flags = record.get("flags") or {}
    today = now.date().isoformat()
    name = _name(prefs)
    if (
        _clock_reached(prefs.get("morning_greeting"), now)
        and flags.get("greet_day") != today
    ):
        plan.marks["greet_day"] = today
        plan.texts.append(_pick(_MORNING, user_id, today).format(name=name))
    if (
        _clock_reached(prefs.get("checkin_nudge"), now)
        and flags.get("nudge_day") != today
    ):
        plan.checkin = True
    if now.hour >= DAY_EVENT_HOUR:
        if (
            prefs.get("birthday") == f"{now:%m-%d}"
            and flags.get("birthday_year") != now.year
        ):
            plan.marks["birthday_year"] = now.year
            plan.texts.append(f"🎂 {name}生日快乐！愿你新的一岁开开心心~")
        sent = {
            k: v for k, v in (flags.get("countdown_sent") or {}).items() if v == today
        }
        for item in record.get("countdowns", []):
            key = str(item.get("id"))
            if (
                item.get("notify", True)
                and item.get("date") == today
                and key not in sent
            ):
                sent[key] = today
                plan.marks["countdown_sent"] = sent
                plan.texts.append(f"📅 今天就是「{item['title']}」啦！")
    return plan


def checkin_nudge_text(missing: int) -> str:
    return f"今天还有 {missing} 个群没签到哦，回我一句“帮我签到”就好~"


async def unchecked_groups(user_id: int, now: datetime) -> int:
    from nonebot_plugin_orm import get_session

    async with get_session() as session:
        statuses = await checkin_overview(session, user_id, now=now)
    return sum(1 for item in statuses if not item.checked_today)


def too_soon(record: dict[str, Any], now: datetime) -> bool:
    last = latest_notice(record)
    if last and now - last < NOTICE_GAP:
        return True
    for row in reversed((record.get("offers") or {}).get("log") or []):
        if isinstance(row, dict) and row.get("status") in {"sent", "delivery_unknown"}:
            at = parse(row.get("at"))
            return at is not None and now - at < NOTICE_GAP
    return False


async def _checkin_count(
    user_id: int, now: datetime, unchecked: CheckinProbe
) -> int | None:
    try:
        return await unchecked(user_id, now)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊签到提醒查询用户 {user_id} 失败")
        return None


async def _claim_lines(
    user_id: int,
    snapshot: dict[str, Any],
    now: datetime,
    unchecked: CheckinProbe,
    clock: Callable[[], datetime],
) -> list[str]:
    prefs = snapshot["prefs"]
    since = turns.arrivals(user_id)

    def current() -> bool:
        at = clock()
        return (
            agent_on()
            and at.date() == now.date()
            and turns.arrivals(user_id) == since
            and not contact_block(
                prefs, at, paused=auto_paused(user_id), busy=qq_busy(user_id)
            )
        )

    plan = plan_greetings(user_id, snapshot, now)
    if plan.texts or plan.checkin:
        missing = (
            await _checkin_count(user_id, now, unchecked) if plan.checkin else None
        )
        if not current() or (not plan.texts and missing is None):
            return []

        def claim(rec: dict[str, Any]) -> list[str]:
            at = clock()
            if (
                prefs != rec["prefs"]
                or too_soon(rec, at)
                or plan != plan_greetings(user_id, rec, at)
            ):
                return []
            return plan.claim(rec["flags"], at, missing)

        return store.update(user_id, claim, existing=True)

    from src.plugins.yawn_core.affinity_perks import private_nudges

    def can_nudge() -> bool:
        latest = store.load(user_id, existing=True)
        return current() and latest["prefs"] == prefs and not too_soon(latest, clock())

    texts = await private_nudges(user_id, now, name=_name(prefs), allowed=can_nudge)
    if texts:
        store.update(
            user_id,
            lambda rec: rec["flags"].update(last_greeting_at=fmt(clock())),
            existing=True,
        )
    return texts


async def claim_greeting(
    user_id: int,
    snapshot: dict[str, Any],
    now: datetime,
    unchecked: CheckinProbe,
) -> str:
    """签到和好感查完再领用，耗时查询不占用对话锁。"""
    if (
        not agent_on()
        or too_soon(snapshot, now)
        or contact_block(
            snapshot["prefs"],
            now,
            paused=auto_paused(user_id),
            busy=qq_busy(user_id),
        )
    ):
        return ""
    texts = await _claim_lines(user_id, snapshot, now, unchecked, clock_from(now))
    return _voice(snapshot, "\n".join(texts)) if texts else ""
