# ruff: noqa: TID252, C901, DTZ007, PLR2004, PLR0912, PLR0913, TRY003, E501
"""私聊主从多智能体的任务管理器：主智能体派活，子智能体在后台做，做完汇报。

借鉴 dsh-superagent 的做法：主会话只负责路由和对话，每件事一个独立的执行会话
（子智能体，上下文隔离）；执行有并发槽，超出排队；结果只有完成 / 等你回答 / 失败
三种结局；状态先存后做，重启不会假装还在跑。

- 任务记录存在个人数据 JSON 的 ``tasks``（最近 ``MAX_TASKS`` 个），不建表；
- 并发：每人同时运行 ``PRIVATE_AGENT_TASK_PER_USER`` 个、全站 ``…_TASK_SLOTS`` 个，
  其余排队；每人排队最多同样多个，再多拒绝；每人每天 ``…_TASK_DAILY`` 个；
- 子智能体每做完一步调用 ``report_progress``，这里直接发一条模板进度消息（不过模型，
  不占回合锁；免打扰时段不发，每个任务最多 ``MAX_PROGRESS_MESSAGES`` 条）；
- 结束后交给登记的汇报函数（``private_agent.report_task``）：拿回合锁，由主智能体用
  人设转述；免打扰时段完成且离派活超过 ``QUIET_GRACE`` 的结果先压着，免打扰结束再发；
- ``ask_user`` → 等你回答：子智能体上下文留在内存（``CONTEXT_TTL``），用户回答后带着
  原上下文续做；上下文丢了（重启/过期）就把回答并进任务单重做；
- Bot 启动时，``queued``/``running`` 的任务记为失败（重启中断），不自动重跑。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from ..private_chat_bridge import private_agent_config
from . import private_store as store
from .context import as_beijing, now_beijing
from .log import dbg, dbg_exc
from .tool_args import (
    ERROR_INVALID_ARGS,
    ERROR_NOT_FOUND,
    ERROR_PERMISSION,
    ERROR_QUOTA,
    ToolError,
)

MAX_TASKS = 20
MAX_PROGRESS_MESSAGES = 20
# 发给他的进度记几条（主智能体资料里的 told_him、汇报时别再重复）
MAX_TOLD = 6
ASKED_LIMIT = 200
DIALOGUE_LIMIT = 1600
FOLLOW_UP_DETAILS = 1500
CONTEXT_TTL = timedelta(hours=24)
QUIET_GRACE = timedelta(minutes=10)
ACTIVE = frozenset({"queued", "running"})
OPEN = frozenset({"queued", "running", "blocked"})
STATUS_LABELS = {
    "queued": "排队中",
    "running": "进行中",
    "blocked": "等你回答",
    "done": "已完成",
    "failed": "没做成",
    "cancelled": "已取消",
}

Reporter = Callable[[Any, int, dict[str, Any]], Awaitable[bool]]
Notifier = Callable[[Any, int, str], Awaitable[bool]]

_reporter: Reporter | None = None
_notifier: Notifier | None = None
_running: dict[str, asyncio.Task[Any]] = {}
_contexts: dict[str, tuple[list[dict[str, Any]], float]] = {}
_bots: dict[int, Any] = {}
_user_sems: dict[int | str, asyncio.Semaphore] = {}
_global_sem: asyncio.Semaphore | None = None
_global_size = 0
_report_locks: dict[int, asyncio.Lock] = {}


def _daily_limit(user_id: int) -> int:
    """每人每天能派几件活：后台上限 + 好感等级加成（affinity_perks，读余额缓存；0=不限时不变）。"""

    base = int(private_agent_config.private_agent_task_daily)
    try:
        from ..affinity_perks import bonus_limit

        return bonus_limit(base, user_id, "private_task_bonus")
    except Exception:  # noqa: BLE001
        return base


def register_reporter(
    reporter: Reporter | None, notifier: Notifier | None = None
) -> None:
    global _reporter, _notifier  # noqa: PLW0603
    _reporter = reporter
    _notifier = notifier


def tasks_enabled() -> bool:
    return bool(
        private_agent_config.private_agent_enabled
        and private_agent_config.private_agent_tasks_enabled
    )


def _key(user_id: int, task_id: str) -> str:
    return f"{int(user_id)}:{task_id}"


def _fmt(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _global() -> asyncio.Semaphore:
    global _global_sem, _global_size  # noqa: PLW0603
    size = int(private_agent_config.private_agent_task_slots)
    if _global_sem is None or _global_size != size:
        _global_sem = asyncio.Semaphore(size)
        _global_size = size
    return _global_sem


def _user_sem(user_id: int | str) -> asyncio.Semaphore:
    size = int(private_agent_config.private_agent_task_per_user)
    sem = _user_sems.get(user_id)
    if sem is None or getattr(sem, "_yawn_size", None) != size:
        sem = asyncio.Semaphore(size)
        sem._yawn_size = size  # type: ignore[attr-defined]
        _user_sems[user_id] = sem
    return sem


@contextlib.asynccontextmanager
async def worker_slots(actor: int | str) -> AsyncIterator[None]:
    """Share configured global and per-actor capacity across delivery platforms."""
    async with _user_sem(actor), _global():
        yield


# ── 记录读写 ──────────────────────────────────────────────────────────────


def find_record_task(record: dict[str, Any], task_id: str) -> dict[str, Any] | None:
    for item in record.get("tasks", []):
        if item.get("id") == task_id:
            return item
    return None


def _update_task(user_id: int, task_id: str, **fields: Any) -> dict[str, Any] | None:
    def change(record: dict[str, Any]) -> dict[str, Any] | None:
        item = find_record_task(record, task_id)
        if item is None:
            return None
        item.update(fields)
        return dict(item)

    return store.update(user_id, change)


def get_task(user_id: int, task_id: str) -> dict[str, Any] | None:
    item = find_record_task(store.load(user_id), task_id)
    return dict(item) if item else None


def _trim(record: dict[str, Any]) -> None:
    tasks = record["tasks"]
    while len(tasks) > MAX_TASKS:
        old = next((item for item in tasks if item.get("status") not in OPEN), None)
        if old is None:
            break
        tasks.remove(old)


def view(task: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """给模型 / WebUI 看的任务视图（不含子智能体内部数据）。"""

    now = now or now_beijing()
    row: dict[str, Any] = {
        "id": task.get("id"),
        "title": task.get("title"),
        "status": STATUS_LABELS.get(str(task.get("status")), task.get("status")),
        "state": task.get("status"),
    }
    started = _parse(task.get("started_at"))
    finished = _parse(task.get("finished_at"))
    if started:
        seconds = int(((finished or now) - started).total_seconds())
        row["elapsed"] = (
            f"{seconds // 60} 分 {seconds % 60} 秒"
            if seconds >= 60
            else f"{seconds} 秒"
        )
    if task.get("member"):
        row["member"] = task.get("member")
    if task.get("project"):
        row["project"] = task.get("project")
    if (
        task.get("depends_on")
        and task.get("status") == "queued"
        and not task.get("spawned")
    ):
        row["waiting_for_teammates"] = task.get("depends_on")
    plan = task.get("plan") or []
    if plan:
        done = sum(1 for step in plan if step.get("done"))
        row["plan"] = f"{done}/{len(plan)} 步"
    progress = task.get("progress") or []
    if progress:
        row["last_progress"] = progress[-1].get("note")
    told = task.get("told") or []
    if told:
        row["told_him"] = told[-2:]
    if task.get("asked"):
        row["asked"] = str(task.get("asked"))[:80]
    if task.get("follow_up_of"):
        row["follow_up_of"] = task.get("follow_up_of")
    if task.get("status") in {"done", "failed", "blocked"}:
        row["reported"] = task.get("reported_state") == task.get("status")
    if task.get("status") == "blocked":
        row["waiting_for_you"] = task.get("question")
    if task.get("status") == "done":
        row["summary"] = task.get("summary")
        if task.get("files"):
            row["files"] = len(task.get("files") or [])
    if task.get("status") == "failed":
        row["reason"] = task.get("error")
    return row


def list_record_tasks(
    record: dict[str, Any], *, limit: int = 10
) -> list[dict[str, Any]]:
    return [view(item) for item in reversed(record.get("tasks", []))][:limit]


def list_tasks(user_id: int, *, limit: int = 10) -> list[dict[str, Any]]:
    return list_record_tasks(store.load(user_id), limit=limit)


def append_record_task(record: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    """Allocate an ordinary private task ID inside the caller's exact record."""
    task = {**task, "id": f"t{store.next_id(record)}"}
    record["tasks"].append(task)
    _trim(record)
    return task


def context_digest(user_id: int, now: datetime) -> list[dict[str, Any]]:
    """私聊上下文里的 tasks：所有没结束的 + 最近 6 小时内结束的（最多 5 个）。"""

    rows = []
    for item in reversed(store.load(user_id).get("tasks", [])):
        if item.get("status") in OPEN:
            rows.append(view(item, now))
            continue
        finished = _parse(item.get("finished_at"))
        if finished and now - finished <= timedelta(hours=6):
            # 结论留着：他接着问“第二点展开说说”时，主智能体知道自己做过什么。
            rows.append(view(item, now))
    return rows[:5]


def result_detail(user_id: int, task_id: str) -> dict[str, Any]:
    """一件事的完整结果（tasks 的 result 动作）：结论、要点、文件、原话。"""

    task = get_task(user_id, task_id)
    if task is None:
        raise ToolError(
            f"没有 {task_id}", code=ERROR_NOT_FOUND, hint="先用 tasks list 看编号"
        )
    row = view(task)
    for key in ("summary", "details", "files", "question", "error"):
        if task.get(key):
            row[key] = task.get(key)
    if task.get("asked"):
        row["asked"] = task.get("asked")
    return row


def follow_up_brief(
    record: dict[str, Any], task_id: str, *, include_files: bool = True
) -> str:
    """Build original task continuation context from an already scoped record."""
    previous = find_record_task(record, task_id)
    if previous is None or previous.get("status") != "done":
        raise ToolError(
            f"{task_id} 不是一件做完的事",
            code=ERROR_NOT_FOUND,
            hint="follow_up_of 写做完的那件事的编号（tasks list 里 state=done 的）",
        )
    files = " ".join(previous.get("files") or []) if include_files else ""
    parts = [
        f"【接着上次的「{previous.get('title')}」做】上次的结论：{previous.get('summary') or ''}",
    ]
    if previous.get("details"):
        parts.append(f"上次的要点：{str(previous['details'])[:FOLLOW_UP_DETAILS]}")
    if files:
        parts.append(f"上次的文件：{files}")
    return "\n".join(parts)


# ── 派活 ──────────────────────────────────────────────────────────────────


def reserve_daily_task_quota(
    flags: dict[str, Any], *, now: datetime, daily: int, cost: int = 1
) -> None:
    """Use the original task quota on flags for an already authorized actor."""
    today = as_beijing(now).date().isoformat()
    used = int(flags.get("task_used") or 0) if flags.get("task_day") == today else 0
    if daily and used + cost > daily:
        if cost == 1:
            raise ToolError(
                f"今天的小助手任务已经用完了（{daily} 个）",
                code=ERROR_QUOTA,
                hint="如实说明，可以自己尽力回答",
            )
        raise ToolError(
            f"今天的小助手任务额度不够了（每天 {daily} 个）",
            code=ERROR_QUOTA,
            hint="如实说明",
        )
    flags["task_day"] = today
    flags["task_used"] = used + cost



def new_task_fields(
    *,
    title: str,
    goal: str,
    brief: str,
    toolsets: list[str],
    save_to_notes: bool,
    now: datetime,
    origin: str,
    awaiting_confirmation: bool = False,
) -> dict[str, Any]:
    """Build the original task fields before adding transport or user context."""
    return {
        "title": title,
        "goal": goal,
        "brief": brief,
        "toolsets": toolsets,
        "save_to_notes": bool(save_to_notes),
        "status": "blocked" if awaiting_confirmation else "queued",
        "created_at": _fmt(as_beijing(now)),
        "progress": [],
        "origin": origin,
    }


def start_task(
    bot: Any,
    user_id: int,
    *,
    title: str,
    goal: str,
    brief: str,
    toolsets: list[str],
    save_to_notes: bool,
    now: datetime,
    dialogue: str = "",
    asked: str = "",
    voice: dict[str, Any] | None = None,
    call_them: str = "",
    follow_up_of: str | None = None,
    origin: str = "model",
) -> dict[str, Any]:
    """登记一个任务并在后台开跑；返回给主智能体的结果。超限抛 ``ToolError``。

    ``dialogue``（最近聊天节选）、``asked``（他的原话）、``voice``（人设短卡）、
    ``call_them``（他的称呼）由系统自动带上，子智能体据此用同一个口吻说话；
    ``follow_up_of`` 是接着做的上一件事，它的结论和文件并进任务单。
    """

    if not tasks_enabled():
        raise ToolError(
            "管理员没有开放小助手任务",
            code=ERROR_PERMISSION,
            hint="自己尽力回答，或如实说做不了",
        )
    per_user = int(private_agent_config.private_agent_task_per_user)
    daily = _daily_limit(user_id)

    def create(record: dict[str, Any]) -> dict[str, Any]:
        tasks = record["tasks"]
        active = [item for item in tasks if item.get("status") in ACTIVE]
        if len(active) >= per_user * 2:
            raise ToolError(
                f"他已经有 {len(active)} 个任务在做或在排队了",
                code=ERROR_QUOTA,
                hint="先告诉他等前面的做完，或问他要不要取消某个",
            )
        flags = record["flags"]
        reserve_daily_task_quota(flags, now=now, daily=daily)
        full_brief = brief
        if follow_up_of:
            full_brief = f"{brief}\n{follow_up_brief(record, follow_up_of)}".strip()[
                :4000
            ]
        # 派活那句回复也算一次“刚跟他说过话”，紧跟着的进度不用再发。
        flags["progress_last_at"] = time.time()
        task = new_task_fields(
            title=title, goal=goal, brief=full_brief, toolsets=toolsets,
            save_to_notes=save_to_notes, now=now, origin=origin,
        )
        if dialogue:
            task["dialogue"] = dialogue[:DIALOGUE_LIMIT]
        if asked:
            task["asked"] = asked[:ASKED_LIMIT]
        if voice:
            task["voice"] = dict(voice)
        if call_them:
            task["call_them"] = call_them[:20]
        if follow_up_of:
            task["follow_up_of"] = follow_up_of
        task = append_record_task(record, task)
        return {
            "task": dict(task),
            "running": len([i for i in active if i.get("status") == "running"]),
            "queued": len(active),
        }

    created = store.update(user_id, create)
    task = created["task"]
    _bots[user_id] = bot
    _spawn(user_id, task["id"])
    dbg(f"私聊用户 {user_id} 派出子任务 {task['id']} 「{title}」 tools={toolsets}")
    payload: dict[str, Any] = {
        "task_id": task["id"],
        "title": title,
        "status": "已派出",
    }
    if created["queued"] >= per_user:
        payload["status"] = "排队中"
        payload["note"] = f"他前面还有 {created['queued']} 个任务，轮到才会开始"
    payload["next"] = (
        "用你自己的口吻简短回他一句你去弄了（比如“我去查一下，弄好跟你说”），别提小助手、后台、编号；"
        "做的过程中系统会用你的口吻报进度，做完你会收到结果再告诉他；不要现在编结果"
    )
    return payload


def _spawn(user_id: int, task_id: str, *, answer: str | None = None) -> None:
    key = _key(user_id, task_id)
    runner = asyncio.create_task(_drive(user_id, task_id, answer=answer))
    track_runner(key, runner)


def track_runner(key: str, runner: asyncio.Task[Any]) -> None:
    _running[key] = runner
    runner.add_done_callback(
        lambda _t, k=key: _running.pop(k, None) if _running.get(k) is _t else None
    )


def runner_active(key: str) -> bool:
    runner = _running.get(key)
    return runner is not None and not runner.done()


def stop_runner(key: str) -> None:
    runner = _running.pop(key, None)
    _contexts.pop(key, None)
    if runner is not None and not runner.done():
        runner.cancel()


async def _drive(user_id: int, task_id: str, *, answer: str | None = None) -> None:
    from .private_worker import run_worker

    timeout = float(private_agent_config.private_agent_task_timeout_seconds)
    max_rounds = int(private_agent_config.private_agent_task_max_rounds)
    try:
        async with worker_slots(user_id):
            task = get_task(user_id, task_id)
            if task is None or task.get("status") != "queued":
                return
            now = now_beijing()
            task = (
                _update_task(
                    user_id,
                    task_id,
                    status="running",
                    started_at=task.get("started_at") or _fmt(now),
                )
                or task
            )
            key = _key(user_id, task_id)
            messages = take_worker_context(key)
            if answer and messages is None:
                # 上下文没了（重启或过期）：把回答并进任务单，从头做。
                task["brief"] = (
                    f"{task.get('brief') or ''}\n用户补充：{answer}".strip()[:2000]
                )
                _update_task(user_id, task_id, brief=task["brief"])

            async def progress(note: str, step: int | None, total: int | None) -> None:
                await _on_progress(user_id, task_id, note, step, total)

            try:
                outcome = await asyncio.wait_for(
                    run_worker(
                        task,
                        user_id=user_id,
                        now=now,
                        max_rounds=max_rounds,
                        messages=messages,
                        answer=answer if messages is not None else None,
                        on_progress=progress,
                        continuations=int(
                            private_agent_config.private_agent_task_continuations
                        ),
                    ),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                last = (get_task(user_id, task_id) or {}).get("progress") or []
                note = f"，做到：{last[-1]['note']}" if last else ""
                _finish(
                    user_id,
                    task_id,
                    status="failed",
                    error=f"超过 {int(timeout // 60)} 分钟没做完{note}",
                )
            else:
                fields: dict[str, Any] = {
                    "status": outcome.status,
                    "rounds": int(task.get("rounds") or 0) + outcome.rounds,
                    "seen_refs": task.get("seen_refs") or [],
                }
                if outcome.status == "blocked":
                    fields["question"] = outcome.question
                    save_worker_context(key, outcome.messages)
                    _update_task(user_id, task_id, **fields)
                else:
                    fields.update(
                        summary=outcome.summary,
                        details=outcome.details,
                        files=outcome.files,
                        error=outcome.error,
                    )
                    _finish(user_id, task_id, **fields)
    except asyncio.CancelledError:
        current = get_task(user_id, task_id)
        if current and current.get("status") in OPEN:
            _finish(user_id, task_id, status="cancelled")
        raise
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} 子任务 {task_id} 异常")
        _finish(user_id, task_id, status="failed", error="小助手出了点问题")
    final = get_task(user_id, task_id)
    if final is None or final.get("status") == "cancelled":
        if final is not None and final.get("project"):
            await _advance_project(user_id, str(final["project"]))
        return
    if final.get("project") and final.get("status") in {"done", "failed"}:
        # 项目成员不单独汇报：推进依赖它的队友，全部结束后整体汇报一次。
        await _advance_project(user_id, str(final["project"]))
        return
    if final.get("status") == "done" and final.get("save_to_notes"):
        _save_note(user_id, final)
    await deliver_report(user_id, task_id)


def _finish(user_id: int, task_id: str, **fields: Any) -> None:
    fields.setdefault("finished_at", _fmt(now_beijing()))
    _update_task(user_id, task_id, **fields)


def save_worker_context(key: str, messages: list[dict[str, Any]]) -> None:
    _prune_contexts()
    _contexts[key] = (messages, time.time())


def has_worker_context(key: str) -> bool:
    saved = _contexts.get(key)
    if saved is not None and time.time() - saved[1] < CONTEXT_TTL.total_seconds():
        return True
    _contexts.pop(key, None)
    return False


def take_worker_context(key: str) -> list[dict[str, Any]] | None:
    return _contexts.pop(key)[0] if has_worker_context(key) else None


def _prune_contexts() -> None:
    cutoff = time.time() - CONTEXT_TTL.total_seconds()
    for key in [k for k, (_m, at) in _contexts.items() if at < cutoff]:
        _contexts.pop(key, None)


def _save_note(user_id: int, task: dict[str, Any]) -> None:
    from .private_organizer import notes

    files = " ".join(task.get("files") or [])
    content = f"「{task.get('title')}」{task.get('summary') or ''}"
    if files:
        content = f"{content}（文件：{files}）"
    try:
        notes(
            user_id,
            {"action": "add", "content": content[:300], "tag": "小助手"},
            now_beijing(),
        )
        _update_task(user_id, task["id"], saved_note=True)
    except Exception as exc:  # noqa: BLE001
        dbg(f"私聊用户 {user_id} 子任务结果存笔记失败: {exc}")
        _update_task(user_id, task["id"], saved_note=False)


# ── 多成员项目：分工、依赖、整体汇报 ─────────────────────────────────────

MAX_MEMBERS = 6
MAX_PROJECTS = 10
TERMINAL = frozenset({"done", "failed", "cancelled"})


def _find_project(record: dict[str, Any], project_id: str) -> dict[str, Any] | None:
    for item in record.get("projects", []):
        if item.get("id") == project_id:
            return item
    return None


def _clean_members(
    raw: Any, *, scoped_toolsets: frozenset[str] | None = None
) -> list[dict[str, Any]]:
    """Validate the original graph; a scoped adapter can limit worker tools."""
    from .private_organizer import clean_text

    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_MEMBERS:
        raise ToolError(
            f"members 要有 2~{MAX_MEMBERS} 个成员",
            code=ERROR_INVALID_ARGS,
            hint="一个人就能做完的用 delegate_task",
        )
    members: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ToolError(f"第 {index} 个成员格式不对", code=ERROR_INVALID_ARGS)
        name = clean_text(item.get("name") or f"成员{index}", limit=12, field="成员名")
        if name in names or name.lower() in {"main", "all"}:
            raise ToolError(f"成员名 {name} 重复或不能用", code=ERROR_INVALID_ARGS)
        names.add(name)
        requested_tools = item.get("tools") or []
        if scoped_toolsets is not None and any(
            str(tool) not in scoped_toolsets for tool in requested_tools
        ):
            raise ToolError(f"成员 {name} 不能使用工具", code=ERROR_PERMISSION)
        permitted = (
            {"web", "computer", "toolbox"} if scoped_toolsets is None else scoped_toolsets
        )
        tools = sorted({str(t) for t in requested_tools if str(t) in permitted})
        if not tools and scoped_toolsets is None:
            raise ToolError(
                f"成员 {name} 的 tools 只能选 web/computer",
                code=ERROR_INVALID_ARGS,
            )
        members.append(
            {
                "name": name,
                "goal": clean_text(item.get("goal"), limit=600, field=f"{name} 的目标"),
                "tools": tools,
                "depends_on": [
                    str(dep).strip()
                    for dep in item.get("depends_on") or []
                    if str(dep).strip()
                ],
            }
        )
    for member in members:
        unknown = [
            dep
            for dep in member["depends_on"]
            if dep not in names or dep == member["name"]
        ]
        if unknown:
            raise ToolError(
                f"{member['name']} 依赖的 {'、'.join(unknown)} 不是别的成员",
                code=ERROR_INVALID_ARGS,
                hint="depends_on 写其他成员的 name",
            )
    # 有环就没人能开工。
    order: list[str] = []
    pending = {m["name"]: set(m["depends_on"]) for m in members}
    while pending:
        ready = [name for name, deps in pending.items() if deps <= set(order)]
        if not ready:
            raise ToolError(
                "成员之间的依赖成了环",
                code=ERROR_INVALID_ARGS,
                hint="去掉互相等待的依赖",
            )
        order.extend(sorted(ready))
        for name in ready:
            pending.pop(name)
    return members


def create_project_record(
    record: dict[str, Any],
    *,
    title: str,
    goal: str,
    brief: str,
    members: list[dict[str, Any]],
    save_to_notes: bool,
    now: datetime,
    dialogue: str = "",
    asked: str = "",
    voice: dict[str, Any] | None = None,
    call_them: str = "",
    member_brief: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Create the existing QQ project graph inside a preauthorized record.

    The caller supplies validated members and quota. An isolated transport may
    restrict the per-member input without changing QQ's default task briefs.
    """
    project_id = f"P{store.next_id(record)}"
    ids: dict[str, str] = {}
    for member in members:
        ids[member["name"]] = f"t{store.next_id(record)}"
    roster = "、".join(
        f"{m['name']}（{ids[m['name']]}）：{m['goal'][:40]}" for m in members
    )
    for member in members:
        record["tasks"].append(
            {
                "id": ids[member["name"]],
                "title": f"{title}·{member['name']}"[:24],
                "goal": member["goal"],
                "brief": (
                    member_brief(member["name"]) if member_brief is not None
                    else (
                        f"{brief}\n这是项目「{title}」（总目标：{goal}）里你负责的部分。"
                        f"团队成员：{roster}。"
                    ).strip()[:2000]
                ),
                "toolsets": member["tools"],
                "save_to_notes": False,
                "status": "queued",
                "created_at": _fmt(now),
                "progress": [],
                "project": project_id,
                "project_title": title,
                "member": member["name"],
                "depends_on": [ids[dep] for dep in member["depends_on"]],
                **({"dialogue": dialogue[:DIALOGUE_LIMIT]} if dialogue else {}),
                **({"asked": asked[:ASKED_LIMIT]} if asked else {}),
                **({"voice": dict(voice)} if voice else {}),
                **({"call_them": call_them[:20]} if call_them else {}),
            }
        )
    projects = record.setdefault("projects", [])
    projects.append(
        {
            "id": project_id,
            "title": title,
            "goal": goal,
            "members": [ids[m["name"]] for m in members],
            "status": "running",
            "created_at": _fmt(now),
            "save_to_notes": bool(save_to_notes),
            **({"asked": asked[:ASKED_LIMIT]} if asked else {}),
        }
    )
    del projects[:-MAX_PROJECTS]
    _trim(record)
    return {"project_id": project_id, "ids": ids}


def start_project(
    bot: Any,
    user_id: int,
    *,
    title: str,
    goal: str,
    brief: str,
    members: Any,
    save_to_notes: bool,
    now: datetime,
    dialogue: str = "",
    asked: str = "",
    voice: dict[str, Any] | None = None,
    call_them: str = "",
) -> dict[str, Any]:
    """登记一个多成员项目：每个成员一个任务，没有依赖的先开工。"""

    if not tasks_enabled():
        raise ToolError(
            "管理员没有开放小助手任务",
            code=ERROR_PERMISSION,
            hint="自己尽力回答，或如实说做不了",
        )
    cleaned = _clean_members(members)
    per_user = int(private_agent_config.private_agent_task_per_user)
    daily = _daily_limit(user_id)

    def create(record: dict[str, Any]) -> dict[str, Any]:
        tasks = record["tasks"]
        active = [item for item in tasks if item.get("status") in ACTIVE]
        if len(active) + len(cleaned) > per_user * 2:
            raise ToolError(
                f"他已经有 {len(active)} 个任务在做或在排队了，装不下 {len(cleaned)} 个成员",
                code=ERROR_QUOTA,
                hint="先等前面的做完，或把项目拆小",
            )
        flags = record["flags"]
        reserve_daily_task_quota(flags, now=now, daily=daily, cost=len(cleaned))
        flags["progress_last_at"] = time.time()
        return create_project_record(
            record, title=title, goal=goal, brief=brief, members=cleaned,
            save_to_notes=save_to_notes, now=now, dialogue=dialogue, asked=asked,
            voice=voice, call_them=call_them,
        )

    created = store.update(user_id, create)
    _bots[user_id] = bot
    started = []
    for member in cleaned:
        if not member["depends_on"]:
            task_id = created["ids"][member["name"]]
            _update_task(user_id, task_id, spawned=True)
            _spawn(user_id, task_id)
            started.append(member["name"])
    dbg(
        f"私聊用户 {user_id} 开了项目 {created['project_id']} 「{title}」 成员 {list(created['ids'])}"
    )
    return {
        "project_id": created["project_id"],
        "title": title,
        "members": [
            {
                "name": name,
                "task_id": task_id,
                "status": "已开工" if name in started else "等队友",
            }
            for name, task_id in created["ids"].items()
        ],
        "next": "用你自己的口吻简短回他一句你去弄了（别说组队、小助手、成员），做完会一起告诉他；中途他补充要求就用 tasks message 转给对应成员",
    }


def _dependency_brief(record: dict[str, Any], task: dict[str, Any]) -> str:
    parts = []
    for dep_id in task.get("depends_on") or []:
        dep = find_record_task(record, dep_id)
        if dep is None:
            continue
        name = dep.get("member") or dep_id
        if dep.get("status") == "done":
            files = " ".join(dep.get("files") or [])
            parts.append(
                f"【{name} 的成果】{dep.get('summary') or ''}\n{(dep.get('details') or '')[:1500]}"
                + (f"\n文件：{files}" if files else "")
            )
        else:
            parts.append(
                f"【{name} 没做成】{dep.get('error') or dep.get('status')}；你自己想办法补上缺的部分"
            )
    return "\n".join(parts)


def _project_members(
    record: dict[str, Any], project: dict[str, Any]
) -> list[dict[str, Any]]:
    members = [
        item for item in record.get("tasks", []) if item.get("project") == project["id"]
    ]
    by_id = {item["id"]: item for item in members}
    ordered = [by_id.pop(ident) for ident in project.get("members", []) if ident in by_id]
    return [*ordered, *by_id.values()]


def advance_record_project(
    record: dict[str, Any], project_id: str, *, now: datetime
) -> tuple[list[str], bool]:
    """Apply the original project scheduler to an already authorized task record."""

    project = _find_project(record, project_id)
    if project is None:
        return [], False
    members = _project_members(record, project)
    ready: list[str] = []
    for item in members:
        if item.get("status") != "queued" or item.get("spawned"):
            continue
        deps = [find_record_task(record, dep) for dep in item.get("depends_on") or []]
        if all(dep is None or dep.get("status") in TERMINAL for dep in deps):
            extra = _dependency_brief(record, item)
            if extra:
                item["brief"] = f"{item.get('brief') or ''}\n{extra}".strip()[:6000]
            item["spawned"] = True
            ready.append(str(item["id"]))
    finished = bool(members) and all(item.get("status") in TERMINAL for item in members)
    if finished and project.get("status") == "running":
        project["status"] = "finished"
        project["finished_at"] = _fmt(now)
    else:
        finished = False
    return ready, finished


async def _advance_project(user_id: int, project_id: str) -> None:
    """有成员结束：依赖都结束了的成员开工；全部结束就整体汇报一次。"""

    ready, finished = store.update(
        user_id,
        lambda record: advance_record_project(record, project_id, now=now_beijing()),
    )
    for task_id in ready:
        _spawn(user_id, task_id)
    if finished:
        await deliver_project_report(user_id, project_id)


def record_project_summary(
    record: dict[str, Any], project_id: str
) -> dict[str, Any] | None:
    """Build the standard project result from an already authorized task record."""

    project = _find_project(record, project_id)
    if project is None:
        return None
    members = _project_members(record, project)
    done = [item for item in members if item.get("status") == "done"]
    files: list[str] = []
    for item in done:
        for ref in item.get("files") or []:
            if ref not in files:
                files.append(ref)
    lines = []
    for item in members:
        label = item.get("member") or item.get("id")
        if item.get("status") == "done":
            lines.append(f"{label}：{item.get('summary') or ''}")
        else:
            lines.append(
                f"{label}：没做成（{item.get('error') or STATUS_LABELS.get(str(item.get('status')))}）"
            )
    # 有依赖关系时，最后一个完成的成员通常是负责汇总的那个。
    lead = done[-1] if done else None
    return {
        "id": project_id,
        "title": project.get("title"),
        "status": "done" if done else "failed",
        "summary": (lead or {}).get("summary") or "；".join(lines)[:600],
        "details": (
            "\n".join(lines) + ("\n" + (lead or {}).get("details", "") if lead else "")
        )[:2500],
        "files": files[:6],
        "error": "成员都没做成" if not done else "",
        "project": True,
        "save_to_notes": project.get("save_to_notes"),
        "asked": project.get("asked")
        or next((item.get("asked") for item in members if item.get("asked")), ""),
        "told": [note for item in members for note in item.get("told") or []][
            -MAX_TOLD:
        ],
    }


def project_summary(user_id: int, project_id: str) -> dict[str, Any] | None:
    """把项目各成员的结果合成一个“任务”，交给主智能体汇报。"""

    return record_project_summary(store.load(user_id), project_id)


async def deliver_project_report(user_id: int, project_id: str) -> bool:
    summary = project_summary(user_id, project_id)
    if summary is None or _reporter is None:
        return False
    if summary["status"] == "done" and summary.get("save_to_notes"):
        with contextlib.suppress(Exception):
            from .private_organizer import notes

            notes(
                user_id,
                {
                    "action": "add",
                    "content": f"「{summary['title']}」{summary['summary']}"[:300],
                    "tag": "小助手",
                },
                now_beijing(),
            )
    try:
        async with _report_lock(user_id):
            return bool(await _reporter(_bots.get(user_id), user_id, summary))
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} 项目 {project_id} 汇报失败")
        return False


def list_projects(user_id: int) -> list[dict[str, Any]]:
    record = store.load(user_id)
    rows = []
    for project in reversed(record.get("projects", [])):
        members = [
            view(item)
            for item in record.get("tasks", [])
            if item.get("project") == project.get("id")
        ]
        rows.append(
            {
                "id": project.get("id"),
                "title": project.get("title"),
                "status": project.get("status"),
                "members": members,
            }
        )
    return rows


def message_task(bot: Any, user_id: int, target: str, text: str) -> dict[str, Any]:
    """主智能体给小助手发消息（target 是任务编号、成员名或 all）。"""

    from . import private_team

    result = private_team.post(user_id, private_team.MAIN, target, text, bot=bot)
    return {**result, "note": "它下一步就能看到；要它回话时它会发到 helper_messages"}


# ── 进度与汇报 ────────────────────────────────────────────────────────────


def _quiet(user_id: int, now: datetime) -> bool:
    from .private_organizer import in_quiet_hours

    try:
        return in_quiet_hours(store.load(user_id).get("prefs") or {}, now)
    except Exception:  # noqa: BLE001
        return False


def progress_text(
    task: dict[str, Any],
    note: str,
    step: int | None,
    total: int | None,
    *,
    several: bool = False,
    style: str | None = None,
) -> str:
    """进度消息。natural（默认）像本人随口报一声；template 是旧的「标题」 n/m：… 模板。"""

    from .private_voice import natural_progress

    style = style or str(private_agent_config.private_agent_progress_style)
    if style == "natural":
        title = task.get("project_title") or task.get("title") or ""
        return natural_progress(
            note, title=str(title), step=step, total=total, several=several
        )
    counter = ""
    if step and total and step <= total:
        counter = f" {step}/{total}"
    elif step:
        counter = f" 第{step}步"
    return f"「{task.get('title')}」{counter}：{note}"


def _open_threads(record: dict[str, Any]) -> int:
    """他现在有几件事在做（一个项目算一件）。"""

    keys = {
        item.get("project") or item.get("id")
        for item in record.get("tasks", [])
        if item.get("status") in OPEN
    }
    return len(keys)


def append_record_progress(
    item: dict[str, Any], note: str, step: int | None, total: int | None,
    now: datetime,
) -> None:
    item.setdefault("progress", []).append(
        {"at": _fmt(now), "note": note, "step": step, "total": total}
    )
    item["progress"] = item["progress"][-MAX_PROGRESS_MESSAGES:]


async def _on_progress(
    user_id: int, task_id: str, note: str, step: int | None, total: int | None
) -> None:
    now = now_beijing()
    gap = float(private_agent_config.private_agent_progress_min_gap_seconds)

    def add(record: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
        item = find_record_task(record, task_id)
        if item is None:
            return None
        previous = item.get("progress") or []
        repeated = bool(previous) and previous[-1].get("note") == note
        append_record_progress(item, note, step, total, now)
        sent = int(item.get("progress_sent") or 0)
        if sent >= MAX_PROGRESS_MESSAGES:
            return dict(item), "cap"
        if repeated:
            return dict(item), "repeat"
        flags = record["flags"]
        last = float(flags.get("progress_last_at") or 0)
        if gap and time.time() - last < gap:
            return dict(item), "gap"
        item["progress_sent"] = sent + 1
        flags["progress_last_at"] = time.time()
        return dict(item), "send"

    added = store.update(user_id, add)
    if added is None:
        return
    task, decision = added
    if decision != "send" or _quiet(user_id, now) or _notifier is None:
        if decision != "send":
            dbg(f"私聊用户 {user_id} 子任务 {task_id} 进度不发（{decision}）")
        return
    several = _open_threads(store.load(user_id)) > 1
    text = progress_text(task, note, step, total, several=several)
    if not text:
        return
    try:
        ok = await _notifier(_bots.get(user_id), user_id, text)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} 子任务进度发送失败(忽略)")
        return
    if ok is not False:

        def told(record: dict[str, Any]) -> None:
            item = find_record_task(record, task_id)
            if item is not None:
                item["told"] = [*(item.get("told") or []), text][-MAX_TOLD:]

        store.update(user_id, told)


REPORTABLE = frozenset({"done", "failed", "blocked"})


def _needs_report(item: dict[str, Any]) -> bool:
    return (
        item.get("status") in REPORTABLE
        and item.get("reported_state") != item.get("status")
        and not item.get("project")
    )


def unreported_results(user_id: int) -> list[dict[str, Any]]:
    """做完/没做成/等回答、还没告诉他、也没被免打扰压着的结果（不含项目成员）。"""

    return [
        dict(item)
        for item in store.load(user_id).get("tasks", [])
        if _needs_report(item) and not item.get("held")
    ]


def mark_reported(user_id: int, task_ids: list[str], *, via: str = "report") -> None:
    """这些结果已经告诉他了（汇报轮，或顺进了他正在聊的那一轮）。"""

    if not task_ids:
        return
    stamp = _fmt(now_beijing())
    wanted = set(task_ids)

    def mark(record: dict[str, Any]) -> None:
        for item in record.get("tasks", []):
            if item.get("id") in wanted:
                item.update(
                    held=False,
                    reported_state=item.get("status"),
                    reported_at=stamp,
                    reported_via=via,
                )

    store.update(user_id, mark)


def _report_lock(user_id: int) -> asyncio.Lock:
    lock = _report_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _report_locks[user_id] = lock
    return lock


async def deliver_report(user_id: int, task_id: str, *, force: bool = False) -> bool:
    """把结束（或等回答）的任务交给主智能体转述；免打扰中先压着。

    前后脚做完的几件事（``PRIVATE_AGENT_REPORT_BATCH_SECONDS`` 内）合成一次汇报：
    主任务带 ``batch``（其余几件）交给汇报函数，成功后一起标记已汇报。
    """

    task = get_task(user_id, task_id)
    if task is None or not _needs_report(task):
        return False
    now = now_beijing()
    created = _parse(task.get("created_at")) or now
    if not force and _quiet(user_id, now) and now - created > QUIET_GRACE:
        _update_task(user_id, task_id, held=True)
        dbg(f"私聊用户 {user_id} 子任务 {task_id} 在免打扰时段完成，结束后再汇报")
        return False
    if _reporter is None:
        return False
    wait = float(private_agent_config.private_agent_report_batch_seconds)
    if wait > 0:
        await asyncio.sleep(wait)
    async with _report_lock(user_id):
        task = get_task(user_id, task_id)
        if task is None or task.get("reported_state") == task.get("status"):
            # 等的这几秒里，已经顺着他正在聊的话告诉他了，或者被同批汇报带走了。
            return True
        others = [
            item
            for item in unreported_results(user_id)
            if item.get("id") != task_id and item.get("status") in {"done", "failed"}
        ]
        payload = dict(task)
        if others and task.get("status") in {"done", "failed"}:
            payload["batch"] = others
        try:
            ok = await _reporter(_bots.get(user_id), user_id, payload)
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊用户 {user_id} 子任务 {task_id} 汇报失败")
            ok = False
        if ok:
            mark_reported(
                user_id,
                [task_id, *[str(item["id"]) for item in payload.get("batch") or []]],
            )
        return ok


async def flush_held(now: datetime) -> int:
    """调度器每 20 秒调一次：免打扰结束后补发压着的汇报。"""

    sent = 0
    for user_id in store.known_user_ids():
        if _quiet(user_id, now):
            continue
        record = store.load(user_id)
        for item in record.get("tasks", []):
            if item.get("held") and await deliver_report(
                user_id, str(item.get("id")), force=True
            ):
                sent += 1
    return sent


# ── 用户侧操作 ────────────────────────────────────────────────────────────


def cancel_record_task(record: dict[str, Any], task_id: str) -> dict[str, Any]:
    task = find_record_task(record, task_id)
    if task is None:
        raise ToolError(
            f"没有任务 {task_id}", code=ERROR_NOT_FOUND, hint="先用 tasks list 看编号"
        )
    if task.get("status") not in OPEN:
        return {
            "task_id": task_id,
            "status": STATUS_LABELS.get(str(task.get("status"))),
            "note": "任务已经结束了",
        }
    task.update(status="cancelled", finished_at=_fmt(now_beijing()))
    return {"task_id": task_id, "status": "已取消"}


def cancel_task(user_id: int, task_id: str) -> dict[str, Any]:
    def change(record: dict[str, Any]) -> tuple[dict[str, Any], str]:
        result = cancel_record_task(record, task_id)
        task = find_record_task(record, task_id) or {}
        return result, str(task.get("project") or "")

    result, project = store.update(user_id, change)
    if "note" not in result:
        stop_runner(_key(user_id, task_id))
        if project:
            # 项目成员被取消：等它的队友照常开工，全部结束后整体汇报。
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(
                    _advance_project(user_id, project)
                )
    return result


def cancel_all(user_id: int) -> int:
    count = 0
    for item in store.load(user_id).get("tasks", []):
        if item.get("status") in OPEN:
            with contextlib.suppress(ToolError):
                cancel_task(user_id, str(item["id"]))
                count += 1
    return count


def answered_task_fields() -> dict[str, Any]:
    """Shared blocked-to-queued fields; the transport owns the answer itself."""
    return {"status": "queued", "question": "", "reported_state": None}


def answer_task(bot: Any, user_id: int, task_id: str, answer: str) -> dict[str, Any]:
    task = get_task(user_id, task_id)
    if task is None:
        raise ToolError(
            f"没有任务 {task_id}", code=ERROR_NOT_FOUND, hint="先用 tasks list 看编号"
        )
    if task.get("status") != "blocked":
        raise ToolError("这个任务没有在等他回答", code=ERROR_INVALID_ARGS)
    _update_task(
        user_id,
        task_id,
        answer=answer[:500],
        **answered_task_fields(),
    )
    _bots[user_id] = bot
    _spawn(user_id, task_id, answer=answer)
    return {"task_id": task_id, "status": "已转交，小助手接着做"}


def interrupt_active_task(
    task: dict[str, Any], *, now: datetime, reason: str = "Bot 重启，任务中断了"
) -> bool:
    """Settle a task whose runner is gone, without replaying or re-reporting it."""
    if task.get("status") not in ACTIVE:
        return False
    task.update(
        status="failed", error=reason, finished_at=_fmt(as_beijing(now)), reported_state="failed"
    )
    return True


def recover_on_startup() -> int:
    """进程刚起来时：上次没跑完的任务一律记失败（重启中断）。"""

    count = 0
    now = now_beijing()
    for user_id in store.known_user_ids():

        def fix(record: dict[str, Any]) -> int:
            changed = 0
            for item in record.get("tasks", []):
                if interrupt_active_task(item, now=now):
                    changed += 1
                elif item.get("status") == "blocked":
                    # 上下文在内存里已经没了，回答时会从头做。
                    item["context_lost"] = True
            return changed

        try:
            count += store.update(user_id, fix)
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊子任务恢复失败 用户 {user_id}")
    return count


def stats_today(now: datetime) -> dict[str, int]:
    today = now.date().isoformat()
    counts = {"created": 0, "running": 0, "queued": 0, "failed": 0, "done": 0}
    for user_id in store.known_user_ids():
        for item in store.load(user_id).get("tasks", []):
            if not str(item.get("created_at") or "").startswith(today):
                continue
            counts["created"] += 1
            status = str(item.get("status"))
            if status in counts:
                counts[status] += 1
    return counts


async def shutdown() -> None:
    for runner in list(_running.values()):
        runner.cancel()
    for runner in list(_running.values()):
        with contextlib.suppress(BaseException):
            await runner


def reset_state_for_tests() -> None:
    global _global_sem, _global_size  # noqa: PLW0603
    _running.clear()
    _contexts.clear()
    _bots.clear()
    _user_sems.clear()
    _report_locks.clear()
    _global_sem = None
    _global_size = 0


__all__ = [
    "MAX_MEMBERS",
    "STATUS_LABELS",
    "answer_task",
    "cancel_all",
    "cancel_task",
    "context_digest",
    "deliver_project_report",
    "deliver_report",
    "flush_held",
    "get_task",
    "list_projects",
    "list_tasks",
    "mark_reported",
    "message_task",
    "progress_text",
    "project_summary",
    "recover_on_startup",
    "register_reporter",
    "result_detail",
    "start_project",
    "start_task",
    "stats_today",
    "tasks_enabled",
    "unreported_results",
    "view",
]
