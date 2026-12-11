"""Telegram queue and status commands sharing the persisted Fanqie worker."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from nonebot_plugin_orm import get_session

from src.plugins.yawn_core.command_identity import command_storage_ids
from src.plugins.yawn_core.platform.command import CommandActor

from .commands import _parse_range, config
from .models import FanqieJob
from .provider import FanqieProvider, FanqieProviderError
from .state import submit_job
from .telegram_queue_delivery import TelegramQueueTarget, telegram_queue_enabled

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import IncomingMessage

_QUEUE = re.compile(r"排队\s+(\d{6,32})\s+([0-9]{1,6}-[0-9]{1,6})")
_STATUS = re.compile(r"任务\s+(\d{1,16})")
_STATUS_LABEL = {
    "queued": "排队中",
    "running": "下载中",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}


def queue_or_status_command(argument: str) -> bool:
    return argument.split(maxsplit=1)[:1] in (["排队"], ["任务"])


async def _status(
    job_id: int, target: TelegramQueueTarget, owner: int, group_id: int | None,
) -> str:
    async with get_session() as db:
        job = await db.get(FanqieJob, job_id)
        if (
            job is None
            or job.telegram_bot_id != target.bot_id
            or job.telegram_user_id != target.user_id
            or job.requester_user_id != owner
            or (group_id is not None and job.group_id != group_id)
        ):
            return "没有找到你可以在这里查看的 Telegram 任务。"
        state = _STATUS_LABEL.get(job.status, "未知状态")
        sending = (
            "成品已发送。"
            if job.send_status == "sent"
            else (job.send_error or job.last_error or "") if group_id is None else ""
        )
        return (
            f"番茄任务 #{job.id}：{state}"
            f"（{job.completed_chapters}/{job.total_chapters}）。{sending}"
        )


async def telegram_queue_command(  # noqa: PLR0911 - explicit command outcomes
    bot: Bot,
    incoming: IncomingMessage,
    query: str,
    allowed: Callable[[], Awaitable[bool]],
) -> str:
    if not telegram_queue_enabled():
        return "Telegram 番茄下载任务尚未启用。"
    request = _QUEUE.fullmatch(query)
    status = _STATUS.fullmatch(query)
    if request is None and status is None:
        return "排队：/番茄小说 排队 书籍ID 1-10；查看：/番茄小说 任务 编号。"
    target = TelegramQueueTarget(bot.self_id, incoming.sender.platform_id)
    async with get_session() as db:
        owner, group = await command_storage_ids(
            CommandActor(incoming.sender, incoming.chat), db
        )
    if not await allowed():
        return "Telegram 授权已变化。"
    if status is not None:
        return await _status(int(status[1]), target, owner, group)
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
