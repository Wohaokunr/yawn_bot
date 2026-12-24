# ruff: noqa: TID252, PLR0913, TRY003
"""提议日志、个人偏好与用户反馈。只有确认发出的提议可以等待回答。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..schedule import fmt, parse
from .policy import KIND_LABELS, OfferSettings

if TYPE_CHECKING:
    from .candidates import Candidate

MAX_REPLY_TURNS = 3
MAX_LOG = 40
MAX_SEEN = 200
MAX_TEXT = 300
OUTCOMES = ("accepted", "declined", "later")
OUTCOME_LABELS = {
    "accepted": "他答应了",
    "declined": "他说不用",
    "later": "他说晚点再说",
    "replied": "回了话（没明确表态）",
    "ignored": "没回",
}
STATUS_LABELS = {
    "sent": "问了",
    "skipped": "看了一圈没问",
    "user_spoke": "正要问时他先说话了",
    "failed": "生成或发送失败",
    "delivery_unknown": "未确认送达",
    "no_candidates": "没找到值得问的事",
}
FAILED_RETRY_MINUTES = 30


def state(record: dict[str, Any]) -> dict[str, Any]:
    """``record["offers"]``，缺的字段补上（原地）。"""

    data = record.get("offers")
    if not isinstance(data, dict):
        data = {}
        record["offers"] = data
    if not isinstance(data.get("prefs"), dict):
        data["prefs"] = {}
    if not isinstance(data.get("log"), list):
        data["log"] = []
    data["log"] = [row for row in data["log"] if isinstance(row, dict)]
    if not isinstance(data.get("seen"), dict):
        data["seen"] = {}
    prefs = data["prefs"]
    if not isinstance(prefs.get("muted_kinds"), dict):
        prefs["muted_kinds"] = {}
    return data


def peek(record: dict[str, Any]) -> dict[str, Any]:
    """只读视图（不改 record）。"""

    raw = record.get("offers")
    if not isinstance(raw, dict):
        return state({})
    raw_prefs = raw.get("prefs")
    prefs: dict[str, Any] = raw_prefs if isinstance(raw_prefs, dict) else {}
    return state({"offers": {**raw, "prefs": {**prefs}}})


def muted_kinds(record: dict[str, Any], now: datetime) -> dict[str, str]:
    """他说过“这类不用问”的种类 → 静音到什么时候（"forever" 表示一直）。"""

    found = {}
    for kind, until in peek(record)["prefs"]["muted_kinds"].items():
        if until == "forever" or (parse(until) or now) > now:
            found[str(kind)] = str(until)
    return found


def user_enabled(record: dict[str, Any], settings: OfferSettings) -> bool:
    flag = peek(record)["prefs"].get("enabled")
    return settings.default_on if flag is None else bool(flag)


def interval_hours(record: dict[str, Any], settings: OfferSettings) -> float:
    own = peek(record)["prefs"].get("interval_hours")
    if own is None:
        return float(settings.interval_hours)
    try:
        return max(float(own), float(settings.user_min_interval_hours))
    except (TypeError, ValueError):
        return float(settings.interval_hours)


def _attempts(data: dict[str, Any]) -> list[dict[str, Any]]:
    """算进“上一次提议”的记录：问了的、模型看完决定不问的。"""

    return [
        row
        for row in data["log"]
        if row.get("status") in {"sent", "skipped", "delivery_unknown"}
    ]


def last_attempt_at(data: dict[str, Any]) -> datetime | None:
    rows = _attempts(data)
    return parse(rows[-1].get("at")) if rows else None


def unanswered(data: dict[str, Any], last_user_at: datetime | None) -> int:
    """最近连着几次问了没回（他上一次开口之后发出的提议条数）。"""

    count = 0
    for row in reversed(data["log"]):
        if row.get("status") != "sent":
            continue
        at = parse(row.get("at"))
        if at is None or (last_user_at is not None and at <= last_user_at):
            break
        if row.get("replied_at") or row.get("outcome") in {*OUTCOMES, "replied"}:
            break
        count += 1
    return count


def sent_today(data: dict[str, Any], now: datetime) -> int:
    today = now.strftime("%Y-%m-%d")
    return sum(
        1
        for row in data["log"]
        if row.get("status") == "sent" and str(row.get("at", "")).startswith(today)
    )


def close_pending(data: dict[str, Any], now: datetime) -> None:
    """过期或被新问题取代后关闭。用户有说话但没表态，和没回复分开统计。"""
    row = _pending(data)
    if row is not None:
        row["outcome"] = "replied" if row.get("replied_at") else "ignored"
        row["outcome_at"] = fmt(now)
    data.pop("pending", None)


def _new_id(data: dict[str, Any]) -> str:
    number = int(data.get("next_id") or 1)
    data["next_id"] = number + 1
    return f"o{number}"


def record_attempt(
    record: dict[str, Any],
    status: str,
    now: datetime,
    *,
    candidates: list[Candidate] | None = None,
    picks: list[int] | None = None,
    text: str = "",
    by: str = "auto",
    settings: OfferSettings | None = None,
) -> dict[str, Any]:
    """记一次提议（问了/没问/被他先开口打断/没发出去）；问了的事进入冷却。"""

    data = state(record)
    candidates = candidates or []
    chosen = [candidates[i - 1] for i in (picks or []) if 0 < i <= len(candidates)]
    row: dict[str, Any] = {
        "id": _new_id(data),
        "at": fmt(now),
        "status": status,
        "by": by,
        "items": [{"kind": c.kind, "key": c.key, "what": c.what} for c in chosen],
        "considered": [c.kind for c in candidates],
    }
    if text:
        row["text"] = text[:MAX_TEXT]
    data.pop("last_check", None)
    if status == "sent":
        close_pending(data, now)
        data["pending"] = row["id"]
    if status in {"sent", "delivery_unknown"}:
        for item in chosen:
            data["seen"][item.key] = fmt(now)
        data.pop("retry_at", None)
    elif status == "skipped":
        # 模型看完觉得都不值得问：这些事也冷却一下，免得下次又拿同样的来问
        for item in candidates:
            data["seen"][item.key] = fmt(now)
        data.pop("retry_at", None)
    elif status == "failed":
        data["retry_at"] = fmt(now + timedelta(minutes=FAILED_RETRY_MINUTES))
    data["log"] = [*data["log"], row][-MAX_LOG:]
    if len(data["seen"]) > MAX_SEEN:
        keep = sorted(data["seen"].items(), key=lambda kv: str(kv[1]))[-MAX_SEEN:]
        data["seen"] = dict(keep)
    if settings is not None:
        # 心情关怀在同一份近三天记录上只触发一次。
        horizon = now - max(
            timedelta(days=3), timedelta(hours=settings.item_cooldown_hours)
        )
        data["seen"] = {
            k: v for k, v in data["seen"].items() if (parse(v) or now) >= horizon
        }
    return row


def _pending(data: dict[str, Any]) -> dict[str, Any] | None:
    pending = data.get("pending")
    if not pending:
        return None
    return next(
        (
            row
            for row in reversed(data["log"])
            if row.get("id") == pending
            and row.get("status") == "sent"
            and not row.get("outcome")
        ),
        None,
    )


def pending_offer(
    record: dict[str, Any], now: datetime, settings: OfferSettings
) -> dict[str, Any] | None:
    row = _pending(peek(record))
    if row is None:
        return None
    at = parse(row.get("at"))
    if (
        at is None
        or now < at
        or now - at >= timedelta(hours=settings.answer_window_hours)
    ):
        return None
    return row


def expire_pending(
    record: dict[str, Any], now: datetime, settings: OfferSettings
) -> None:
    if (record.get("offers") or {}).get("pending") and pending_offer(
        record, now, settings
    ) is None:
        close_pending(state(record), now)


def close_from_activity(
    record: dict[str, Any],
    last_user_at: datetime,
    now: datetime,
    settings: OfferSettings,
) -> bool:
    """只有发言时间、没有表态工具的平台，最多能确定用户开口了。"""
    if not (record.get("offers") or {}).get("pending"):
        return False
    row = pending_offer(record, last_user_at, settings)
    if row is not None and last_user_at <= now:
        row["replied_at"] = fmt(last_user_at)
        close_pending(state(record), last_user_at)
    elif pending_offer(record, now, settings) is None:
        close_pending(state(record), now)
    else:
        return False
    return True


def turn_view(
    record: dict[str, Any], now: datetime, settings: OfferSettings
) -> dict[str, Any]:
    """记录对方开口，返回本轮可见的待回应提议。

    过了回答窗口还没表态的提议在这里记成“没回”并清掉。
    """

    data = state(record)
    expire_pending(record, now, settings)
    row = _pending(data)
    if row is None:
        return {}
    row.setdefault("replied_at", fmt(now))
    if int(row.get("turns") or 0) >= MAX_REPLY_TURNS:
        close_pending(data, now)
        return {}
    row["turns"] = int(row.get("turns") or 0) + 1
    return {
        "offer_waiting": {
            "id": row["id"],
            "asked_at": f"{(parse(row.get('at')) or now):%m-%d %H:%M}",
            "you_asked": str(row.get("text") or "")[:160],
            "about": [str(item.get("what") or "") for item in row.get("items", [])],
        }
    }


def resolve(
    record: dict[str, Any],
    outcome: str,
    now: datetime,
    settings: OfferSettings,
    *,
    offer_id: str | None = None,
) -> dict[str, Any]:
    """记下他对提议的态度；说不用的那一类静音几天，晚点再说的事重新计冷却。"""

    if outcome not in OUTCOMES:
        raise ValueError("outcome 只能是 accepted / declined / later")
    data = state(record)
    row = pending_offer(record, now, settings)
    if row is None or (offer_id is not None and offer_id != row["id"]):
        raise LookupError("最近没有问过他要不要帮忙")
    row["outcome"] = outcome
    row["outcome_at"] = fmt(now)
    data.pop("pending", None)
    muted: list[str] = []
    if outcome == "declined" and int(settings.decline_mute_days) > 0:
        until = fmt(now + timedelta(days=int(settings.decline_mute_days)))
        for item in row.get("items", []):
            kind = str(item.get("kind") or "")
            if kind:
                existing = data["prefs"]["muted_kinds"].get(kind)
                if existing != "forever" and (parse(existing) or now) < now + timedelta(
                    days=settings.decline_mute_days
                ):
                    data["prefs"]["muted_kinds"][kind] = until
                muted.append(kind)
    if outcome == "later":
        for item in row.get("items", []):
            data["seen"][str(item.get("key"))] = fmt(now)
    return {
        "id": row["id"],
        "outcome": outcome,
        "muted_kinds": [KIND_LABELS.get(k, (k, ""))[0] for k in muted],
    }


# ── 他自己的设置（offers 工具 / WebUI） ─────────────────────────────────


def set_enabled(record: dict[str, Any], on: bool | None) -> None:  # noqa: FBT001
    prefs = state(record)["prefs"]
    if on is None:
        prefs.pop("enabled", None)
    else:
        prefs["enabled"] = bool(on)
    if on:
        prefs.pop("snooze_until", None)


def snooze(record: dict[str, Any], now: datetime, hours: float) -> str:
    until = fmt(now + timedelta(hours=float(hours)))
    state(record)["prefs"]["snooze_until"] = until
    return until


def set_interval(
    record: dict[str, Any], hours: float | None, settings: OfferSettings
) -> float:
    prefs = state(record)["prefs"]
    if hours is None:
        prefs.pop("interval_hours", None)
        return float(settings.interval_hours)
    value = max(float(hours), float(settings.user_min_interval_hours))
    prefs["interval_hours"] = round(min(value, 48.0), 2)
    return float(prefs["interval_hours"])


def mute_kind(
    record: dict[str, Any], kind: str, now: datetime, days: int | None
) -> str:
    if kind not in KIND_LABELS:
        raise ValueError(f"没有这一类：{kind}")
    until = "forever" if not days else fmt(now + timedelta(days=int(days)))
    state(record)["prefs"]["muted_kinds"][kind] = until
    return until


def unmute_kind(record: dict[str, Any], kind: str) -> bool:
    return state(record)["prefs"]["muted_kinds"].pop(kind, None) is not None


def reset(record: dict[str, Any], *, keep_prefs: bool = True) -> None:
    data = state(record)
    prefs = data["prefs"] if keep_prefs else {}
    record["offers"] = {"prefs": prefs, "log": [], "seen": {}}


def prefs_view(
    record: dict[str, Any], settings: OfferSettings, now: datetime
) -> dict[str, Any]:
    data = peek(record)
    prefs = data["prefs"]
    view: dict[str, Any] = {
        "on": user_enabled(record, settings),
        "proactive": (record.get("prefs") or {}).get("proactive") is not False,
        "own_choice": prefs.get("enabled") is not None,
        "every_hours": interval_hours(record, settings),
    }
    snooze_until = parse(prefs.get("snooze_until"))
    if snooze_until is not None and snooze_until > now:
        view["paused_until"] = fmt(snooze_until)
    muted = muted_kinds(record, now)
    if muted:
        view["muted"] = [
            {
                "kind": k,
                "label": KIND_LABELS.get(k, (k, ""))[0],
                "until": "一直" if v == "forever" else v,
            }
            for k, v in muted.items()
        ]
    return view


def history_view(record: dict[str, Any], limit: int = 10) -> list[dict[str, Any]]:
    rows = peek(record)["log"][-limit:]
    return [
        {
            "id": row.get("id"),
            "at": row.get("at"),
            "status": STATUS_LABELS.get(str(row.get("status")), row.get("status")),
            "about": [str(i.get("what") or "") for i in row.get("items", [])],
            **(
                {
                    "result": OUTCOME_LABELS.get(
                        str(row.get("outcome")), row.get("outcome")
                    )
                }
                if row.get("outcome")
                else {}
            ),
        }
        for row in reversed(rows)
    ]


def stats(record: dict[str, Any]) -> dict[str, int]:
    rows = peek(record)["log"]
    sent = [row for row in rows if row.get("status") == "sent"]
    return {
        "sent": len(sent),
        "skipped": sum(1 for row in rows if row.get("status") == "skipped"),
        "accepted": sum(1 for row in sent if row.get("outcome") == "accepted"),
        "declined": sum(1 for row in sent if row.get("outcome") == "declined"),
        "later": sum(1 for row in sent if row.get("outcome") == "later"),
        "replied": sum(
            1
            for row in sent
            if row.get("outcome") == "replied"
            or (row.get("replied_at") and not row.get("outcome"))
        ),
        "ignored": sum(1 for row in sent if row.get("outcome") == "ignored"),
    }


# ── 私聊工具 offers ─────────────────────────────────────────────────────

TOOL_ACTIONS = (
    "status",
    "on",
    "off",
    "pause",
    "every",
    "mute",
    "unmute",
    "resolve",
    "history",
)
TOOL_DESCRIPTION = (
    "你可以偶尔主动问他要不要帮他做点事（逾期的待办、快到点的提醒、他提过还没下文的事……），这件事由他做主："
    "status 看现在的设置和最近问过什么；off/on 关掉/打开；pause 先别问 hours 小时；"
    "every 改成每隔 hours 小时问一次（不填 hours 恢复默认）；"
    "mute/unmute 某一类事别再拿来问/恢复（kind，days 不填就是一直）；"
    "resolve 记下他对你上次主动提议的态度"
    "（outcome：accepted 答应了/declined 不用/later 晚点再说）；history 最近问过什么。"
    "这里只改提议频率和种类。"
    "所有主动消息的开关在 chat_prefs.proactive，只有他明确要求时才改"
)
TOOL_PROPERTIES: dict[str, Any] = {
    "action": {"type": "string", "enum": list(TOOL_ACTIONS)},
    "hours": {"type": "number", "minimum": 0.5, "maximum": 168},
    "kind": {
        "type": "string",
        "enum": list(KIND_LABELS),
        "description": "事情的种类（status 里能看到）",
    },
    "days": {"type": "integer", "minimum": 1, "maximum": 365},
    "outcome": {"type": "string", "enum": list(OUTCOMES)},
    "id": {
        "type": "string",
        "maxLength": 12,
        "description": "提议编号（o…），省略表示最近一次",
    },
}


def tool_call(  # noqa: PLR0911
    record: dict[str, Any], args: dict[str, Any], now: datetime, settings: OfferSettings
) -> dict[str, Any]:
    """处理 offers 工具，done 表示确实修改了记录。"""

    action = str(args.get("action") or "status")
    if action == "status":
        return {
            "settings": prefs_view(record, settings, now),
            "kinds": [
                {"kind": k, "label": label}
                for k, (label, _desc) in KIND_LABELS.items()
                if settings.kind_on(k)
            ],
            "recent": history_view(record, 3),
            "site_enabled": settings.enabled,
        }
    if action == "history":
        return {"recent": history_view(record, 10), "stats": stats(record)}
    if action in {"on", "off"}:
        set_enabled(record, action == "on")
        return {
            "done": True,
            "action": action,
            "settings": prefs_view(record, settings, now),
        }
    if action == "pause":
        hours = float(args.get("hours") or 24)
        until = snooze(record, now, hours)
        return {"done": True, "action": action, "paused_until": until}
    if action == "every":
        hours = args.get("hours")
        value = set_interval(record, None if hours is None else float(hours), settings)
        note = (
            ""
            if hours is None or float(hours) >= float(settings.user_min_interval_hours)
            else f"最短只能每 {settings.user_min_interval_hours:g} 小时一次"
        )
        return {
            "done": True,
            "action": action,
            "every_hours": value,
            **({"note": note} if note else {}),
        }
    if action in {"mute", "unmute"}:
        kind = str(args.get("kind") or "")
        if not kind:
            raise ValueError("要说是哪一类事（kind）")
        if action == "mute":
            until = mute_kind(record, kind, now, args.get("days"))
            return {
                "done": True,
                "action": action,
                "kind": KIND_LABELS[kind][0],
                "until": "一直" if until == "forever" else until,
            }
        return {
            "done": unmute_kind(record, kind),
            "action": action,
            "kind": KIND_LABELS.get(kind, (kind, ""))[0],
        }
    if action == "resolve":
        outcome = str(args.get("outcome") or "")
        result = resolve(record, outcome, now, settings, offer_id=args.get("id"))
        return {"done": True, "action": action, **result}
    raise ValueError(f"未知操作 {action}")
