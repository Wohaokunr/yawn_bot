"""Telegram queue and status commands sharing the persisted Fanqie worker."""

from __future__ import annotations

import re
from secrets import token_urlsafe
from time import monotonic
from typing import TYPE_CHECKING

from nonebot_plugin_orm import get_session
from sqlalchemy import select

from src.plugins.yawn_core.command_identity import command_storage_ids
from src.plugins.yawn_core.platform.command import CommandActor

from . import state
from .commands import _parse_range, config
from .models import FanqieJob
from .provider import FanqieProvider, FanqieProviderError
from .state import TelegramJobSelection, submit_job
from .telegram_queue_delivery import TelegramQueueTarget, telegram_queue_enabled

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import IncomingMessage

_QUEUE = re.compile(r"排队\s+(\d{6,32})\s+([0-9]{1,6}-[0-9]{1,6})")
_STATUS = re.compile(
    r"任务\s+([1-9][0-9]{0,15})(?:\s+(取消|重试|发送|删除|确认删除 [a-zA-Z0-9_-]{16}))?"
)
_ACTIONS = "操作：/番茄任务 编号 取消|重试|发送|删除。"
_MISSING = "没有找到你可以在这里查看的 Telegram 任务。"
_deletions: dict[
    tuple[TelegramQueueTarget, int, int | None], tuple[TelegramJobSelection, str, float]
] = {}
_STATUS_LABEL = {
    "queued": "排队中",
    "running": "下载中",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}


def queue_or_status_command(argument: str) -> bool:
    return argument.split(maxsplit=1)[:1] in (["排队"], ["任务"])


def _summary(job: FanqieJob) -> str:
    label = _STATUS_LABEL.get(job.status, "未知状态")
    sent = {"sent": "成品已发送。", "failed": "未确认送达。"}.get(job.send_status, "")
    return (
        f"番茄任务 #{job.id}：{label}"
        f"（{job.completed_chapters}/{job.total_chapters}）。{sent}"
    )


async def _jobs(
    target: TelegramQueueTarget,
    owner: int,
    group: int | None,
    job_id: int | None,
) -> list[FanqieJob]:
    # No QQ rows, other bots, unrelated rooms, book content or raw upstream errors.
    query = select(FanqieJob).where(
        FanqieJob.telegram_bot_id == target.bot_id,
        FanqieJob.telegram_user_id == target.user_id,
        FanqieJob.requester_user_id == owner,
        FanqieJob.group_id == group,
    )
    if job_id is not None:
        query = query.where(FanqieJob.id == job_id)
    async with get_session() as db:
        rows = await db.scalars(query.order_by(FanqieJob.id.desc()).limit(20))
        return list(rows.all())


async def _status(
    job_id: int,
    target: TelegramQueueTarget,
    owner: int,
    group_id: int | None,
) -> str:
    jobs = await _jobs(target, owner, group_id, job_id)
    return _summary(jobs[0]) if jobs else _MISSING


def _confirm_delete(choice: TelegramJobSelection, action: str) -> str | None:
    now = monotonic()
    for expired in [key for key, row in _deletions.items() if row[2] <= now]:
        _deletions.pop(expired, None)
    key = choice.target, choice.owner, choice.group
    if action == "删除":
        token = token_urlsafe(12)
        _deletions[key] = (choice, token, now + 120)
        return (
            f"将永久删除番茄任务 #{choice.job_id} 及其本地文件，不能撤销。"
            f"两分钟内由本人在这里发送：/番茄任务 {choice.job_id} 确认删除 {token}"
        )
    previous = _deletions.get(key)
    if not previous or previous[:2] != (choice, action.removeprefix("确认删除 ")):
        return "删除确认已失效，请重新指定任务。"
    del _deletions[key]
    return None


async def _manage(  # noqa: PLR0911 - explicit command outcomes
    choice: TelegramJobSelection,
    action: str,
    allowed: Callable[[], Awaitable[bool]],
) -> str:
    job_id = choice.job_id
    if not await allowed() or not telegram_queue_enabled():
        return "Telegram 授权已变化。"
    if action == "取消":
        ok = await state.cancel_job(job_id, selection=choice)
        return "已提交取消请求。" if ok else "当前不能取消这项任务。"
    if action == "发送":
        ok, _ = await state.deliver_job(job_id, selection=choice)
        return "成品已私发给请求者。" if ok else "未确认成品送达，请先查看私聊。"
    if action == "重试":
        async with state._submit_lock:
            if not await allowed():
                return "Telegram 授权已变化。"
            ok, error = await state.retry_job(job_id, selection=choice)
        return "任务已重新排队。" if ok else (error or "未能重新排队。")
    if not action.startswith(("删除", "确认删除 ")):
        return "未知任务操作。"
    if prompt := _confirm_delete(choice, action):
        return prompt
    async with state._submit_lock:
        if not await allowed():
            return "Telegram 授权已变化。"
        ok = await state.delete_job(job_id, selection=choice)
    return "任务及本地文件已删除。" if ok else "未确认删除，任务可能已变化。"


async def telegram_queue_command(  # noqa: C901, PLR0911 - explicit command outcomes
    bot: Bot,
    incoming: IncomingMessage,
    query: str,
    allowed: Callable[[], Awaitable[bool]],
) -> str:
    if not telegram_queue_enabled():
        return "Telegram 番茄下载任务尚未启用。"
    request = _QUEUE.fullmatch(query)
    status = _STATUS.fullmatch(query)
    if request is None and status is None and query != "任务":
        return "排队：/番茄小说 排队 书籍ID 1-10；查看：/番茄任务 [编号]；" + _ACTIONS
    target = TelegramQueueTarget(bot.self_id, incoming.sender.platform_id)
    async with get_session() as db:
        owner, group = await command_storage_ids(
            CommandActor(incoming.sender, incoming.chat), db
        )
    if not await allowed():
        return "Telegram 授权已变化。"
    if query == "任务":
        rows = await _jobs(target, owner, group, None)
        if not rows:
            return "这里没有你的番茄任务。"
        return "\n".join([*map(_summary, rows), _ACTIONS])
    if status is not None:
        if not status[2]:
            return await _status(int(status[1]), target, owner, group)
        jobs = await _jobs(target, owner, group, int(status[1]))
        if not jobs:
            return _MISSING
        job = jobs[0]
        if status[2] == "删除" and job.status in state.ACTIVE_STATUSES:
            return "请先取消任务，等它结束后再删除。"
        selected = TelegramJobSelection(
            target, owner, group, job.id, job.created_at, job.updated_at
        )
        return await _manage(selected, status[2], allowed)
    assert request is not None
    book_id, interval = request.groups()
    try:
        async with FanqieProvider(config) as provider:
            book = await provider.resolve_book_reference(book_id)
            chapters = await provider.list_chapters(book.book_id)
        start, end = _parse_range(interval, len(chapters), config.fanqie_max_chapters)
    except (ValueError, FanqieProviderError):
        return "没有找到公开书目或有效章节范围。"
    if not await allowed():
        return "Telegram 授权已变化，未创建任务。"
    job_id, error = await submit_job(
        owner, group, book, chapters, start, end, telegram_target=target
    )
    if job_id is None:
        return error or "暂时不能创建下载任务。"
    return f"已创建番茄任务 #{job_id}。用 /番茄小说 任务 {job_id} 查看进度。"
