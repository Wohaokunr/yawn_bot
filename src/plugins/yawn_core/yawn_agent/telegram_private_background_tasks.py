"""The shared private task catalog, bound to one DM and one fixed offline preset."""

from __future__ import annotations

import asyncio
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.private_chat_bridge import private_agent_config

from . import private_tasks
from .private_toolbox import date_diff
from .private_tools import TOOLS_BY_NAME, PrivateToolContext, ScopedPrivateLeaf
from .telegram_private_profile import update_telegram_background_tasks
from .tool_args import (
    ERROR_DUPLICATE,
    ERROR_INVALID_ARGS,
    ERROR_NOT_FOUND,
    ERROR_PERMISSION,
    ERROR_QUOTA,
    ToolError,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime
    from pathlib import Path

    from .telegram_private_history import TelegramTextHistoryKey

_CONFIRM = "/确认后台任务"
_ID = r"t[1-9][0-9]{0,9}"
_GOAL = "计算日期间隔"
_DATE = r"([0-9]{4}-[0-9]{2}-[0-9]{2})"
_REQUEST = re.compile(
    rf"(?:请)?(?:帮我)?后台计算日期间隔\s*[:：]?\s*{_DATE}\s*(?:到|至)\s*{_DATE}[。！!]?"
)
_CANCEL = re.compile(rf"(?:请)?(?:帮我)?取消(?:后台)?任务\s*({_ID})[。！!]?")
_CONFIRMATION = re.compile(rf"{_CONFIRM} +({_ID}) +([0-9a-f]{{16}})")
_PRESET = "date_diff"
_TTL = 300
_MAX_PENDING = 3


def is_date_confirmation(text: str) -> bool:
    return text.split(maxsplit=1)[:1] == [_CONFIRM]


def _dates(text: str) -> tuple[date, date] | None:
    if match := _REQUEST.fullmatch(text.strip()):
        try:
            return date.fromisoformat(match[1]), date.fromisoformat(match[2])
        except ValueError:
            pass
    return None


def _not_found() -> ToolError:
    return ToolError("本次私聊没有这个任务。", code=ERROR_NOT_FOUND)


def _safe_view(row: dict[str, Any]) -> dict[str, Any]:
    status = row["state"]
    answer = {
        "id": row["id"],
        "title": _GOAL,
        "state": status,
        "status": "待本人确认" if status == "blocked" else row["status"],
    }
    if status == "done" and re.fullmatch(
        r"相差 -?[0-9]{1,7} 天。", str(row.get("summary"))
    ):
        answer["summary"] = row["summary"]
    return answer


@dataclass(slots=True)
class DateTaskInbox:
    root: Path
    key: TelegramTextHistoryKey
    source: int
    text: str
    now: datetime
    current: Callable[[], Awaitable[bool]]
    dates: tuple[date, date] | None = field(init=False)
    preview: str | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.dates = _dates(self.text)

    def runner_key(self, task_id: str) -> str:
        actor = self.key.actor
        prefix = f"telegram:{self.root}:{self.key.bot_id}:{actor.user.platform_id}"
        return f"{prefix}:{actor.storage_user_id}:{task_id}"

    def sweep(self, record: dict[str, Any]) -> None:
        # Like QQ, a restart interrupts outstanding work; never replay it.
        for row in record["tasks"]:
            if row.get("preset") != _PRESET:
                continue
            state = row["status"]
            expired = state == "blocked" and self.now.timestamp() >= row["expires"]
            interrupted = (
                state in private_tasks.ACTIVE
                and not private_tasks.runner_active(self.runner_key(row["id"]))
            )
            if expired or interrupted:
                row["status"] = "failed"
                row.pop("token", None)

    def leaves(self) -> tuple[ScopedPrivateLeaf, ...]:
        task = TOOLS_BY_NAME["tasks"]
        actions = ["list", "result"]
        cancel = _CANCEL.fullmatch(self.text.strip())
        if cancel:
            actions.append("cancel")
        task = replace(
            task,
            description="查看本私聊的日期任务；只可取消本人点名的任务。",
            properties={
                "action": {**task.properties["action"], "enum": actions},
                "id": {"type": "string", "pattern": "^" + _ID + "$", "maxLength": 11},
            },
            writes=bool(cancel),
        )
        result = (ScopedPrivateLeaf(task, self.manage),)
        if not self.dates:
            return result
        delegate = TOOLS_BY_NAME["delegate_task"]
        delegate = replace(
            delegate,
            description="预览本轮的日期间隔，等本人确认才运行。",
            properties={"goal": {"type": "string", "enum": [_GOAL]}},
        )
        return (*result, ScopedPrivateLeaf(delegate, self.propose))

    async def propose(
        self, args: dict[str, Any], _ctx: PrivateToolContext
    ) -> dict[str, Any]:
        dates = self.dates
        if not dates or args != {"goal": _GOAL} or not await self.current():
            raise ToolError("只能预览本轮本人给出的两个日期。", code=ERROR_PERMISSION)
        token = secrets.token_hex(8)

        def change(record: dict[str, Any]) -> str:
            self.sweep(record)
            if self.source <= record.get("last_source", 0):
                raise ToolError("这条消息已处理。", code=ERROR_DUPLICATE)
            if (
                sum(row["status"] in private_tasks.OPEN for row in record["tasks"])
                >= _MAX_PENDING
            ):
                raise ToolError("请先完成或取消已有任务。", code=ERROR_QUOTA)
            day = self.now.date().isoformat()
            count = record.get("used", 0) if day == record.get("day") else 0
            limit = int(private_agent_config.private_agent_task_daily)
            if limit and count >= limit:
                raise ToolError("今日任务额度已用完。", code=ERROR_QUOTA)
            record.update(last_source=self.source, day=day, used=count + 1)
            row = private_tasks.append_record_task(
                record,
                {
                    "title": _GOAL,
                    "preset": _PRESET,
                    "status": "blocked",
                    "token": token,
                    "source": self.source,
                    "expires": self.now.timestamp() + _TTL,
                    "dates": [d.isoformat() for d in dates],
                },
            )
            return row["id"]

        ident = update_telegram_background_tasks(self.root, self.key, change)
        self.preview = (
            f"预览 {ident}：在本地计算 {dates[0]} 到 {dates[1]} 相差几天。"
            "不联网，不读取文件。"
            f"要运行，请在 5 分钟内发送：{_CONFIRM} {ident} {token}"
        )
        # The nonce is only sent by the native Bot, never to the model.
        return {"needs_confirmation": True, "task_id": ident}

    async def manage(
        self, args: dict[str, Any], _ctx: PrivateToolContext
    ) -> dict[str, Any]:
        if not await self.current():
            raise ToolError("当前私聊授权已变化。", code=ERROR_PERMISSION)
        action, ident = args.get("action"), str(args.get("id") or "")
        if action == "cancel" and (
            not (m := _CANCEL.fullmatch(self.text.strip())) or m[1] != ident
        ):
            raise ToolError("只能取消本轮本人点名的任务。", code=ERROR_PERMISSION)

        def change(record: dict[str, Any]) -> dict[str, Any]:
            self.sweep(record)
            if action == "list" and not ident:
                scoped = {
                    "tasks": [r for r in record["tasks"] if r.get("preset") == _PRESET]
                }
                return {
                    "tasks": [
                        _safe_view(r) for r in private_tasks.list_record_tasks(scoped)
                    ]
                }
            if action not in {"result", "cancel"} or not re.fullmatch(_ID, ident):
                raise ToolError("需要有效的任务编号。", code=ERROR_INVALID_ARGS)
            row = private_tasks.find_record_task(record, ident)
            if row is None or row.get("preset") != _PRESET:
                raise _not_found()
            if action == "result":
                return _safe_view(private_tasks.view(row))
            result = private_tasks.cancel_record_task(record, ident)
            row.pop("token", None)
            return result

        result = update_telegram_background_tasks(self.root, self.key, change)
        if action == "cancel" and "note" not in result:
            private_tasks.stop_runner(self.runner_key(ident))
        return result

    async def confirm(self) -> str:
        match = _CONFIRMATION.fullmatch(self.text.strip())
        rejected = "没有可确认的本人任务，或预览已过期。"
        if not match or not await self.current():
            return rejected
        ident, token = match.groups()

        def claim(record: dict[str, Any]) -> tuple[str, str] | None:
            self.sweep(record)
            row = private_tasks.find_record_task(record, ident)
            if (
                row is None
                or row.get("preset") != _PRESET
                or row["status"] != "blocked"
                or self.source <= row["source"]
                or not secrets.compare_digest(row.get("token", ""), token)
            ):
                return None
            row.pop("token")
            row["status"] = "queued"
            return row["dates"][0], row["dates"][1]

        if not (dates := update_telegram_background_tasks(self.root, self.key, claim)):
            return rejected
        runner = asyncio.create_task(replace(self, text="").run(ident, *dates))
        private_tasks.track_runner(self.runner_key(ident), runner)
        return f"任务 {ident} 已排队。可以问「查看后台任务 {ident}」。"

    async def run(self, ident: str, start: str, end: str) -> None:
        def transition(state: str, **fields: Any) -> bool:
            def change(record: dict[str, Any]) -> bool:
                row = private_tasks.find_record_task(record, ident)
                if (
                    row is None
                    or row.get("preset") != _PRESET
                    or row["status"] not in private_tasks.ACTIVE
                ):
                    return False
                row.update(status=state, **fields)
                return True

            return update_telegram_background_tasks(self.root, self.key, change)

        try:
            if not await self.current():
                transition("failed")
                return
            if transition("running"):
                # The same deterministic QQ toolbox implementation; no model,
                # generic worker, dynamic operation, notes, network or user files.
                result = date_diff(start, end, date.fromisoformat(start))
                transition("done", summary=f"相差 {result['days']} 天。")
        except (OSError, ValueError, KeyError, TypeError):
            # On a store failure, the next authorized access reconciles the job.
            return
