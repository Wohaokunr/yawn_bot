# ruff: noqa: TID252
"""用户委托的进度和结果。只汇报未告知的那次状态，项目按整体汇报。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from src.plugins.yawn_core.private_chat_bridge import (
    private_agent_config,
    private_turn_lock,
)

from ...context.models import now_beijing
from ...runtime.log import dbg_exc
from .. import store
from ..schedule import parse

QUIET_GRACE = timedelta(minutes=10)
Reporter = Callable[[Any, int, dict[str, Any]], Awaitable[bool]]
Notifier = Callable[[Any, int, str], Awaitable[bool]]
_reporter: Reporter | None = None
_notifier: Notifier | None = None
task_bots: dict[int, Any] = {}


def register_reporter(
    reporter: Reporter | None, notifier: Notifier | None = None
) -> None:
    global _reporter, _notifier
    _reporter, _notifier = reporter, notifier


def quiet(record: dict[str, Any], now: datetime) -> bool:
    from ..organizer import in_quiet_hours

    return in_quiet_hours(record.get("prefs") or {}, now)


async def notify_progress(user_id: int, text: str) -> bool:
    if not text or _notifier is None:
        return False
    try:
        return await _notifier(task_bots.get(user_id), user_id, text)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} 子任务进度发送失败")
        return False


def _pending(row: dict[str, Any]) -> bool:
    status = row.get("status")
    if status == row.get("reported_state"):
        return False
    # 成员的完成结果归项目汇总，但等待用户输入的问题必须单独送达。
    return status in {"blocked", "finished"} or (
        status in {"done", "failed"} and not row.get("project")
    )


def _rows(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [*record["tasks"], *record["projects"]]


def _same(row: dict[str, Any], snapshot: dict[str, Any]) -> bool:
    return all(
        row.get(key) == snapshot.get(key)
        for key in ("id", "status", "rounds", "question", "finished_at")
    )


def unreported_results(user_id: int) -> list[dict[str, Any]]:
    """真人聊天可以带上尚未汇报、没有被免打扰压住的任务。"""
    return [
        row
        for row in store.load(user_id)["tasks"]
        if _pending(row) and not row.get("held")
    ]


def mark_reported(
    user_id: int, snapshots: list[dict[str, Any]], *, via: str = "report"
) -> None:
    stamp = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
    expected = {item["id"]: item for item in snapshots}

    def mark(record: dict[str, Any]) -> None:
        for row in _rows(record):
            sent = expected.get(row["id"])
            if sent and _pending(row) and _same(row, sent):
                row.update(
                    held=False,
                    reported_state=row["status"],
                    reported_at=stamp,
                    reported_via=via,
                )

    store.update(user_id, mark, existing=True)


def _defer(user_id: int, record: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    now = now_beijing()
    if not quiet(record, now):
        return False
    # 只给刚刚委托的结果留原有的十分钟宽限，不能夹带其他旧任务。
    if all(
        not row.get("held")
        and now - (parse(row.get("created_at")) or now) <= QUIET_GRACE
        for row in rows
    ):
        return False

    def hold(current: dict[str, Any]) -> None:
        for item in _rows(current):
            if _pending(item) and any(_same(item, old) for old in rows):
                item["held"] = True

    store.update(user_id, hold, existing=True)
    return True


def current_payload(user_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
    """拿到对话锁后复查，去掉已在聊天中告知、被取消或已改为其他状态的任务。"""
    if not payload.get("id"):
        return payload
    record = store.load(user_id)
    if payload.get("project") is True:
        rows = [
            row
            for row in record["projects"]
            if row.get("id") == payload["id"] and _pending(row)
        ]
        return payload if rows and not _defer(user_id, record, rows) else None
    expected = [payload, *payload.get("batch", [])]
    items = {row["id"]: row for row in record["tasks"] if _pending(row)}
    rows = [
        row for item in expected if (row := items.get(item["id"])) and _same(row, item)
    ]
    if not rows or _defer(user_id, record, rows):
        return None
    return {**rows[0], **({"batch": rows[1:]} if len(rows) > 1 else {})}


async def deliver_report(user_id: int, task_id: str) -> bool:
    """共用每用户汇报锁。检查免打扰、合并结果、确认快照都在锁内完成。"""
    if _reporter is None:
        return False
    wait = float(private_agent_config.private_agent_report_batch_seconds)
    if wait > 0:
        await asyncio.sleep(wait)
    async with private_turn_lock(("qq_report", user_id)):
        record = store.load(user_id)
        task = next((item for item in _rows(record) if item.get("id") == task_id), None)
        if not task or not _pending(task) or _defer(user_id, record, [task]):
            return False
        sources = [task]
        if task["status"] == "finished":
            from ..tasks import record_project_summary

            payload = record_project_summary(record, task_id)
            if not payload:
                return False
        else:
            payload = dict(task)
            if task["status"] in {"done", "failed"} and not quiet(
                record, now_beijing()
            ):
                sources.extend(
                    row
                    for row in record["tasks"]
                    if row["id"] != task_id
                    and row["status"] in {"done", "failed"}
                    and _pending(row)
                )
                if len(sources) > 1:
                    payload["batch"] = sources[1:]
        try:
            if not await _reporter(task_bots.get(user_id), user_id, payload):
                return False
            mark_reported(user_id, sources)
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊用户 {user_id} 任务 {task_id} 汇报失败")
            return False
        return True


async def flush_held(now: datetime) -> int:
    """免打扰后的补发与实时汇报使用相同的条件，没有绕过用户偏好的强制路径。"""
    from .. import team as private_team

    sent = 0
    for user_id in store.known_user_ids():
        try:
            record = store.load(user_id, existing=True)
            if quiet(record, now):
                continue
            private_team.resume_questions(user_id, record)
            for item in _rows(record):
                if item.get("held") and _pending(item):
                    sent += int(await deliver_report(user_id, str(item["id"])))
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊用户 {user_id} 延迟汇报失败")
    return sent


def report_payload(task: dict[str, Any]) -> dict[str, Any]:
    """汇报轮/顺带告知用的结果视图；``batch`` 时合成 ``results``。"""

    batch = task.get("batch") or []
    if batch:
        return {
            "results": [_single_payload(item) for item in [task, *batch]],
            "note": "这几件事前后脚做完了，合成一段话一次告诉他",
        }
    return _single_payload(task)


def _single_payload(task: dict[str, Any]) -> dict[str, Any]:
    status = str(task.get("status"))
    payload: dict[str, Any] = {
        "task": task.get("title"),
        "status": {
            "done": "done",
            "blocked": "waiting_for_you",
            "failed": "failed",
        }.get(status, status),
    }
    if task.get("asked"):
        payload["asked"] = str(task.get("asked"))[:200]
    if task.get("told"):
        payload["told_him"] = list(task.get("told") or [])[-4:]
    if status == "done":
        payload["summary"] = task.get("summary")
        if task.get("details"):
            payload["details"] = task.get("details")
        if task.get("files"):
            payload["files"] = task.get("files")
        if task.get("saved_note"):
            payload["saved_to_notes"] = True
    elif status == "blocked":
        payload["question"] = task.get("question")
        payload["task_id"] = task.get("id")
    else:
        payload["reason"] = task.get("error") or task.get("summary") or "没有说明原因"
    return payload


_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def fallback_report(task: dict[str, Any]) -> str:
    """汇报轮模型失败时的兜底：第一人称、不带「标题」，几件事一起时逐件说。"""

    items = [task, *(task.get("batch") or [])]
    parts: list[str] = []
    for item in items:
        status = item.get("status")
        title = str(item.get("title") or "").strip()
        about = f"{title}，" if len(items) > 1 and title else ""
        if status == "done":
            parts.append(f"{about}弄好了：{item.get('summary') or ''}".strip("：，"))
            for ref in item.get("files") or []:
                kind = "图片" if str(ref).lower().endswith(_IMAGE_SUFFIXES) else "文件"
                parts.append(f"[{kind}:{ref}]")
        elif status == "blocked":
            parts.append(f"{about}我想先跟你确认一下：{item.get('question') or ''}")
        else:
            parts.append(f"{about}这个没弄成：{item.get('error') or '出了点问题'}")
    return "|||".join(part for part in parts if part)
