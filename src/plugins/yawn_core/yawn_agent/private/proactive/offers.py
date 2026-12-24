# ruff: noqa: TID252, PLR0913
"""QQ 提议预览、后台生成与受控投递。模型永远不直接发送提议。"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.private_chat_bridge import auto_paused, private_turn_lock
from src.plugins.yawn_core.yawn_agent.adapters.qq.private_delivery import send_qq

from ...runtime.log import dbg_exc
from .. import store
from .. import turn_taking as turns
from ..history import chat_times, record_outgoing
from ..schedule import fmt
from . import feedback
from .candidates import (
    CHECKIN_FROM_HOUR,
    Candidate,
    collect_candidates,
    filter_candidates,
)
from .decision import OfferResult, decide, notice_payload
from .gates import (
    Facts,
    Gate,
    agent_on,
    clock_from,
    env_on,
    evaluate_gate,
    preflight,
    qq_busy,
)
from .policy import OfferSettings, load_settings, record_usage
from .turns import run_opening

if TYPE_CHECKING:
    from datetime import datetime



async def gather_facts(bot: Any, user_id: int, settings: OfferSettings) -> Facts:

    last_user, last_bot = await chat_times(user_id)
    friend: bool | None = None
    if settings.only_friends and bot is not None:
        from ...group.agent_bridge import is_friend

        try:
            friend = await is_friend(bot, user_id)
        except Exception:  # noqa: BLE001
            friend = None
    return Facts(
        last_user_at=last_user,
        last_bot_at=last_bot,
        friend=friend,
        paused=auto_paused(user_id),
        busy=qq_busy(user_id),
        affinity_locked=await _offers_locked(user_id),
        interval_factor=_interval_factor(user_id),
    )


def _interval_factor(user_id: int) -> float:
    """好感主动性决定的提议间隔倍数（读余额缓存，没缓存按 1）。"""

    try:
        from src.plugins.yawn_core.affinity_bond import offer_interval_factor
        from src.plugins.yawn_core.affinity_perks import cached_points

        points = cached_points(user_id)
        return 1.0 if points is None else offer_interval_factor(points)
    except Exception:  # noqa: BLE001
        return 1.0


async def _offers_locked(user_id: int) -> bool:
    """好感玩法开着、而他的等级还没解锁“主动提议”时为 True；查询失败时不打扰。"""

    try:
        from src.plugins.yawn_core.affinity_perks import (
            cached_points,
            has_unlock,
            load_points,
            policy,
        )

        pol = policy()
        if not pol.enabled or pol.unlock_level("offers") is None:
            return False
        points = cached_points(user_id)
        if points is None:
            from nonebot_plugin_orm import get_session

            async with get_session() as session:
                points = await load_points(session, user_id)
        return not has_unlock(points, "offers", pol)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊提议无法确认用户 {user_id} 的解锁状态")
        return True


async def gather_candidates(
    user_id: int, record: dict[str, Any], now: datetime, settings: OfferSettings
) -> list[Candidate]:
    """候选：个人数据里的 + 要现查的（没签到的群、群里转来的事）。"""

    unchecked = 0
    if (
        settings.kind_on("checkin")
        and now.hour >= CHECKIN_FROM_HOUR
        and not (record.get("prefs") or {}).get("checkin_nudge")
    ):
        from .greetings import unchecked_groups

        try:
            unchecked = await unchecked_groups(user_id, now)
        except Exception:  # noqa: BLE001
            dbg_exc(f"主动提议查用户 {user_id} 签到失败(忽略)")
    handoffs: list[dict[str, Any]] = []
    if settings.kind_on("handoff_open"):
        try:
            from ...group.agent_bridge import active_handoffs

            handoffs = active_handoffs(user_id, now)
        except Exception:  # noqa: BLE001
            dbg_exc(f"主动提议读用户 {user_id} 群里转来的事失败(忽略)")
    return collect_candidates(
        record, now, unchecked_groups=unchecked, handoffs=handoffs
    )


# ── 预览（WebUI）──────────────────────────────────────────────────────────


@dataclass(slots=True)
class Plan:
    user_id: int
    gate: Gate
    facts: Facts
    candidates: list[Candidate] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)

    def view(self) -> dict[str, Any]:
        facts = self.facts
        return {
            "user_id": self.user_id,
            "gate": self.gate.view(),
            "facts": {
                "last_user_at": fmt(facts.last_user_at) if facts.last_user_at else None,
                "last_bot_at": fmt(facts.last_bot_at) if facts.last_bot_at else None,
                "friend": facts.friend,
                "paused": facts.paused,
                "busy": facts.busy,
            },
            "candidates": [item.admin_view() for item in self.candidates],
            "dropped": self.dropped,
            "payload": self.payload,
        }


async def plan_for(
    bot: Any,
    user_id: int,
    now: datetime,
    *,
    force: bool = False,
    settings: OfferSettings | None = None,
    preview: bool = False,
) -> Plan:
    """先排除不该打扰的人，再查聊天、好友和候选。预览和正式调度走同一条路。"""
    clock = clock_from(now)
    settings = settings or load_settings()
    record = store.load(user_id)
    facts = Facts(paused=auto_paused(user_id), busy=qq_busy(user_id))
    if not env_on() or not agent_on():
        return Plan(user_id, Gate("env_off" if not env_on() else "agent_off"), facts)
    blocked = preflight(
        record,
        settings,
        now,
        user_id,
        paused=facts.paused,
        busy=facts.busy,
        force=force,
    )
    if blocked and not (preview and blocked.reason == "daily_cap"):
        blocked.today = feedback.sent_today(feedback.peek(record), now)
        return Plan(user_id, blocked, facts)
    facts = await gather_facts(bot, user_id, settings)
    gate = evaluate_gate(record, settings, facts, clock(), user_id, force=force)
    if not gate.ok and not (
        preview
        and evaluate_gate(record, settings, facts, clock(), user_id, force=True).ok
    ):
        return Plan(user_id, gate, facts)
    found = await gather_candidates(user_id, record, clock(), settings)
    # 好友、签到查询期间设置可能变化。此处之后直到发起发送，不再让出事件循环。
    now = clock()
    facts.paused = auto_paused(user_id)
    facts.busy = qq_busy(user_id)
    if store.load(user_id) != record or load_settings() != settings:
        return Plan(user_id, Gate("changed"), facts)
    gate = evaluate_gate(
        record,
        settings,
        facts,
        now,
        user_id,
        force=force,
        agent_on=agent_on(),
        env_on=env_on(),
    )
    plan = Plan(user_id, gate, facts)
    if not gate.ok and not preview:
        return plan
    plan.candidates, plan.dropped = filter_candidates(record, found, settings, now)
    if plan.candidates:
        plan.payload = notice_payload(plan.candidates, settings, facts, now, record)
    elif gate.ok:
        gate.reason = "no_candidates"
    return plan


def _blocked(user_id: int, gate: Gate, now: datetime) -> dict[str, Any]:
    _note_check(user_id, gate, now)
    return {"status": "not_now", "reason": gate.reason, "label": gate.view()["label"]}


async def _settle(
    plan: Plan,
    result: OfferResult,
    now: datetime,
    by: str,
    settings: OfferSettings,
) -> dict[str, Any]:
    user_id, candidates = plan.user_id, plan.candidates
    apply = partial(
        feedback.record_attempt,
        status=result.status,
        now=now,
        candidates=candidates,
        picks=result.picks,
        text=result.text,
        by=by,
        settings=settings,
    )
    try:
        row = store.update(user_id, apply, existing=True)
    except OSError:
        dbg_exc(f"主动提议结果写回失败 用户 {user_id}")
        row = {}
    if result.status == "sent":
        try:
            await record_outgoing(user_id, result.text, now)
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊用户 {user_id} 主动提议入库失败")
    picked = (
        [candidates[i - 1].kind for i in result.picks]
        if result.status == "sent"
        else []
    )
    record_usage(result.status, picked)
    _trace(user_id, result, candidates, by)
    return {
        "status": result.status,
        "id": row.get("id"),
        "text": result.text,
        "picks": result.picks,
    }


async def _draft(bot: Any, plan: Plan) -> OfferResult:
    try:
        raw = await run_opening("offer", bot, plan.user_id, plan.payload)
        return decide(raw, plan.payload)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {plan.user_id} 主动提议回合出错")
        return OfferResult("failed")


async def offer_once(
    bot: Any,
    user_id: int,
    now: datetime,
    *,
    force: bool = False,
    by: str = "auto",
) -> dict[str, Any]:
    """提议之间互斥。慢速生成不占真人的回合锁，只有最终投递和记账与对话串行。"""
    clock = clock_from(now)
    drafting = private_turn_lock(("qq_offer", user_id))
    if drafting.busy():
        # 不写 last_check，否则会让在途提议误判用户资料已变。
        return {"status": "not_now", **Gate("busy").view()}
    async with drafting:
        since = turns.arrivals(user_id)
        settings = load_settings()
        plan = await plan_for(bot, user_id, now, force=force, settings=settings)
        if turns.newer_message_arrived(user_id, since):
            plan.gate = Gate("busy")
        if not plan.gate.ok:
            return _blocked(user_id, plan.gate, clock())
        result = await _draft(bot, plan)
        if turns.newer_message_arrived(user_id, since):
            result = OfferResult("user_spoke")
        elif result.status == "ready":
            fresh = await plan_for(bot, user_id, clock(), force=force)
            if turns.newer_message_arrived(user_id, since):
                result = OfferResult("user_spoke")
            elif not fresh.gate.ok:
                return _blocked(user_id, fresh.gate, clock())
            elif fresh.candidates != plan.candidates or settings != load_settings():
                return _blocked(user_id, Gate("changed"), clock())
            else:
                async with private_turn_lock(user_id):
                    result = result.after_send(await send_qq(bot, user_id, result.text))
                    return await _settle(plan, result, clock(), by, settings)
        return await _settle(plan, result, clock(), by, settings)


def _note_check(user_id: int, gate: Gate, now: datetime) -> None:
    """检查结果有变化或提议过期时才更新记录。"""

    view = gate.view()
    snapshot = store.load(user_id)
    settings = load_settings()
    data = feedback.peek(snapshot)
    current = data.get("last_check") or {}
    expired = (
        data.get("pending") and feedback.pending_offer(snapshot, now, settings) is None
    )
    if not expired and all(
        current.get(k) == view.get(k)
        for k in ("reason", "next_at", "today", "unanswered")
    ):
        return

    def apply(record: dict[str, Any]) -> None:
        feedback.expire_pending(record, now, settings)
        feedback.state(record)["last_check"] = {**view, "at": fmt(now)}

    try:
        store.update(user_id, apply, existing=True)
    except FileNotFoundError:
        return
    except Exception:  # noqa: BLE001
        dbg_exc(f"主动提议记录检查结果失败 用户 {user_id}")


def _trace(
    user_id: int, result: OfferResult, candidates: list[Candidate], by: str
) -> None:
    try:
        from ...runtime.execution_trace import trace_event

        trace_event(
            "decision",
            "私聊主动提议",
            status="error"
            if result.status in {"failed", "delivery_unknown"}
            else "success",
            output={
                "user_id": user_id,
                "status": result.status,
                "picks": result.picks,
                "kinds": [c.kind for c in candidates],
                "by": by,
            },
        )
    except Exception:  # noqa: BLE001
        dbg_exc("主动提议 Trace 记录失败(忽略)")


async def run_offer_tick(now: datetime, bot: Any) -> list[dict[str, Any]]:
    if not env_on() or not agent_on() or not load_settings().enabled:
        return []
    clock = clock_from(now)
    done: list[dict[str, Any]] = []
    for user_id in store.known_user_ids():
        if len(done) >= load_settings().per_tick:
            break
        try:
            result = await offer_once(bot, user_id, clock())
        except Exception:  # noqa: BLE001
            dbg_exc(f"主动提议处理用户 {user_id} 失败")
            continue
        if result["status"] != "not_now":
            done.append({"user_id": user_id, **result})
    return done
