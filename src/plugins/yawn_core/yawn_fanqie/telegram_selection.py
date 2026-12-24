"""Tie public QQ catalog choices to one Telegram actor and delivered prompt."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from hashlib import sha256
from time import monotonic
from typing import TYPE_CHECKING

from nonebot.adapters.telegram.event import GroupMessageEvent, PrivateMessageEvent

from .commands import (
    _book_choice_prompt,
    _confirmation_prompt,
    _parse_range,
    _range_prompt,
    _selected_book,
    config,
)
from .state import submit_job
from .telegram_queue_delivery import TelegramQueueTarget, telegram_queue_enabled

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from .provider import BookSummary, ChapterRef, FanqieProvider

_TTL = 300
_MAX_PROMPTS = 256
_EXPIRED = "请本人在五分钟内回复本会话最新的番茄提示，或重新搜索。"
_CANCEL = "取消请发 /番茄小说 取消。"
_ACTIONS = {"选书", "范围", "确认", "取消", "退出"}
_EVENT = GroupMessageEvent | PrivateMessageEvent


@dataclass(frozen=True, slots=True)
class Origin:
    target: TelegramQueueTarget
    owner: int
    group: int | None
    chat: int


@dataclass(frozen=True, slots=True)
class _Directory:
    book: BookSummary
    count: int
    digest: bytes
    locked: bytes
    interval: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class Page:
    text: str
    choice: tuple[BookSummary, ...] | _Directory | None = None


@dataclass(frozen=True, slots=True)
class _Delivered:
    page: Page
    receipt: int
    expires: float


_pending: dict[Origin, _Delivered] = {}


def choice_command(query: str) -> bool:
    return query.partition(" ")[0] in _ACTIONS


def remember(origin: Origin, page: Page, receipt: int | str | None) -> None:
    """A dropped prompt or stale reply never advances the choice."""
    now = monotonic()
    for key in [k for k, item in _pending.items() if item.expires <= now]:
        del _pending[key]
    if not page.choice or not receipt or not str(receipt).isdecimal():
        return
    number = int(receipt)
    previous = _pending.get(origin)
    if number <= 0 or (previous and previous.receipt >= number):
        return
    if len(_pending) >= _MAX_PROMPTS and not previous:
        del _pending[next(iter(_pending))]
    _pending[origin] = _Delivered(page, number, now + _TTL)


def forget(origin: Origin) -> None:
    _pending.pop(origin, None)


def _matches(event: _EVENT, bot: Bot, previous: _Delivered) -> bool:
    quote = event.reply_to_message
    if (
        not isinstance(quote, (GroupMessageEvent, PrivateMessageEvent))
        or quote.original_message.extract_plain_text() != previous.page.text
        or getattr(quote, "edit_date", None) is not None
        or previous.expires <= monotonic()
    ):
        return False
    if isinstance(event, GroupMessageEvent):
        from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.manage import (
            matches_group_preview,
        )

        return matches_group_preview(bot, event, previous.receipt)
    return (
        isinstance(quote, PrivateMessageEvent)
        and quote.chat.id == event.chat.id
        and quote.message_id == previous.receipt < event.message_id
        and quote.from_.is_bot
        and str(quote.from_.id) == bot.self_id
        and not quote.forward_date
        and quote.via_bot is None
    )


def book_page(books: list[BookSummary], *, ranked: bool = False) -> Page:
    # Only short, public display fields, never raw URLs or provider descriptions.
    public = [
        replace(
            book,
            title=" ".join(book.title.split())[:256],
            author=" ".join(book.author.split())[:128],
            description=book.description[:1000],
            url="",
        )
        for book in books[
            : config.fanqie_rank_limit if ranked else config.fanqie_search_limit
        ]
        if re.fullmatch("[0-9]{1,32}", book.book_id) and book.title.strip()
    ]
    if not public:
        return Page("没有找到公开书籍，请换个书名或作者名。")
    display = [
        replace(item, title=item.title[:60], author=item.author[:40]) for item in public
    ]
    text = _book_choice_prompt(display, ranked=ranked, interactive=False)
    if not telegram_queue_enabled():
        return Page(text)
    return Page(
        text
        + "\n五分钟内回复这条消息发 /番茄小说 选书 1（数字换成列表序号）。"
        + _CANCEL,
        tuple(public),
    )


def _directory(book: BookSummary, chapters: list[ChapterRef]) -> _Directory:
    digest = sha256()
    if not chapters or len(chapters) > 100_000:  # noqa: PLR2004 - bound lock flags in memory
        raise ValueError
    for index, chapter in enumerate(chapters, 1):
        if index != chapter.index or not re.fullmatch("[0-9]{1,32}", chapter.item_id):
            raise ValueError
        digest.update(chapter.item_id.encode("ascii") + b"\n")
    return _Directory(
        book, len(chapters), digest.digest(), bytes(c.is_locked for c in chapters)
    )


async def range_page(
    provider: FanqieProvider,
    book: BookSummary | None,
    allowed: Callable[[], Awaitable[bool]],
) -> Page:
    """Use the same public chapter selection for a numbered result or direct ID."""
    if not book or not re.fullmatch("[0-9]{6,32}", book.book_id):
        return Page("请选择列表中的有效编号，回复原列表重试。")
    if not await allowed():
        return Page(_EXPIRED)
    chapters = await provider.list_chapters(book.book_id)
    if not await allowed():
        return Page(_EXPIRED)
    return Page(
        _range_prompt(book, len(chapters))
        + "\n请回复这条消息发 /番茄小说 范围 1-3，也可指定全书。"
        + _CANCEL,
        _directory(book, chapters),
    )


def _choose_range(directory: _Directory, text: str) -> Page:
    try:
        start, end = _parse_range(text, directory.count, config.fanqie_max_chapters)
    except ValueError as exc:
        return Page(str(exc) + "。请回复原选书提示重新输入。")
    if any(directory.locked[start - 1 : end]):
        return Page("所选范围含未开放章节，请回复原选书提示，仅选免费公开章节。")
    return Page(
        _confirmation_prompt(directory.book, start, end)
        + "\n仅下载免费公开章节，成品只私发本人。回复这条预览发 /番茄小说 确认。"
        + _CANCEL,
        replace(directory, interval=(start, end)),
    )


async def choose(  # noqa: PLR0913, PLR0911 - one bound reply, no new queue
    origin: Origin,
    event: _EVENT,
    bot: Bot,
    query: str,
    provider: FanqieProvider,
    *,
    allowed: Callable[[], Awaitable[bool]],
) -> Page:
    if query in {"取消", "退出"}:
        forget(origin)
        return Page("已退出选书。已创建的任务请用 /番茄任务 管理。")
    previous = _pending.get(origin)
    if (
        not previous
        or not _matches(event, bot, previous)
        or not telegram_queue_enabled()
    ):
        return Page(_EXPIRED)
    selection = previous.page.choice
    action, _, value = query.partition(" ")
    if action == "选书" and isinstance(selection, tuple):
        book = _selected_book(list(selection), value.strip())
        page = await range_page(provider, book, allowed)
        return page if _pending.get(origin) is previous else Page(_EXPIRED)
    if not isinstance(selection, _Directory):
        return Page(_EXPIRED)
    if action == "范围" and selection.interval is None:
        return _choose_range(selection, value)
    if query != "确认" or not selection.interval:
        return Page(_EXPIRED)

    # Claim before the first await; repeated confirmations cannot enqueue twice.
    forget(origin)
    chapters = await provider.list_chapters(selection.book.book_id)
    if _directory(selection.book, chapters) != replace(selection, interval=None):
        return Page("章节目录或开放状态已变化，未创建任务。请重新选书。")
    if previous.expires <= monotonic() or not await allowed():
        return Page(_EXPIRED)
    job_id, error = await submit_job(
        origin.owner,
        origin.group,
        selection.book,
        chapters,
        *selection.interval,
        telegram_target=origin.target,
    )
    if job_id is None:
        return Page(error or "未创建下载任务。")
    return Page(f"已创建番茄任务 #{job_id}。用 /番茄任务 {job_id} 查看进度。")
