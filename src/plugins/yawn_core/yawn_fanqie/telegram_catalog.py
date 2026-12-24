"""Opt-in Telegram group and private entry to the existing public novel catalog."""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, cast

from nonebot import on_message
from nonebot.adapters.telegram import Bot  # noqa: TC002 - runtime matcher dependency
from nonebot.adapters.telegram.event import (
    GroupMessageEvent,
    PrivateMessageEvent,
)
from nonebot.exception import SkippedException
from nonebot.rule import Rule, is_type
from nonebot_plugin_orm import get_session

from src.plugins.yawn_core.command_identity import command_storage_ids
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.message import IncomingMessage, OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.telegram_group import _GROUP_ROUTE_KEY
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.yawn_telegram_adapter import Adapter

from .commands import (
    _RANK_GENDER_CHOICES,
    _RANK_TYPE_CHOICES,
    _parse_search_input,
    config,
)
from .provider import (
    BASE_URL,
    FanqieProvider,
    FanqieProviderError,
    RankGender,
    RankType,
    parse_source,
)
from .telegram_download import download_command, send_public_chapters
from .telegram_queue_command import queue_or_status_command, telegram_queue_command
from .telegram_queue_delivery import (
    TelegramQueueTarget,
    telegram_group_queue_enabled,
    telegram_queue_allowed,
)
from .telegram_selection import (
    Origin,
    Page,
    book_page,
    choice_command,
    choose,
    forget,
    range_page,
    remember,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_COMMANDS = {"/番茄小说", "/番茄下载", "/下载小说"}
_HELP = (
    "搜索：/番茄小说 搜索 书名或作者（也可用「搜索最热」或「搜索最新」）。\n"
    "直达：/番茄小说 书籍ID（也可使用官方书页或阅读页链接）。\n"
    "榜单：/番茄小说 榜单 阅读榜 男频 分类（也可用「新书榜」和「女频」）。\n"
    "输入「/番茄小说 榜单 阅读榜 男频」可先查看分类。"
)
_QUERY_LIMIT = 100
_RANK_REQUIRED_WORDS = 3


def _argument(incoming: IncomingMessage, bot: Bot) -> str | None:
    command = parse_telegram_command(incoming.text, bot.username)
    if command is None:
        return None
    if command[0] in {"/番茄任务", "/小说任务"}:
        return ("任务 " + command[1]).strip()
    return command[1] if command[0] in _COMMANDS else None


def _request(
    event: PrivateMessageEvent, bot: Bot
) -> tuple[IncomingMessage, str] | None:
    incoming = incoming_from_telegram(event)
    if incoming is None or incoming.scope != "private" or incoming.forwarded:
        return None
    if (
        not event.from_.is_bot
        and event.via_bot is None
        and event.forward_from is None
        and event.forward_from_chat is None
        and not event.forward_sender_name
        and getattr(event, "edit_date", None) is None
        and (argument := _argument(incoming, bot)) is not None
    ):
        return incoming, argument
    return None


def _catalog_enabled() -> bool:
    value = os.environ.get("FANQIE_TELEGRAM_CATALOG_ENABLED", "")
    return value.strip().lower() in {"1", "true"}


def _matches(event: PrivateMessageEvent, bot: Bot) -> bool:
    return _catalog_enabled() and _request(event, bot) is not None


_matcher = on_message(
    rule=is_type(PrivateMessageEvent) & Rule(_matches), priority=5, block=True
)


async def _allowed(bot: Bot, incoming: IncomingMessage) -> bool:
    if not _catalog_enabled():
        return False
    async with get_session() as db:
        if not await telegram_private_allowed(
            db, int(bot.self_id), int(incoming.sender.platform_id)
        ):
            return False
        try:
            user, group = await command_storage_ids(
                CommandActor(incoming.sender, incoming.chat), db
            )
        except SkippedException:
            return False
        return await check_feature_permission(user, group, "fanqie", db)


async def _rank(
    provider: FanqieProvider,
    value: str,
    allowed: Callable[[], Awaitable[bool]],
) -> Page:
    parts = value.split(maxsplit=3)
    ranks = {label: key for key, label in _RANK_TYPE_CHOICES}
    genders = {label: key for key, label in _RANK_GENDER_CHOICES}
    if len(parts) < _RANK_REQUIRED_WORDS:
        if len(parts) > 1 and parts[1] in ranks:
            title = parts[1]
            return Page(
                "请选择频道：\n"
                + "\n".join(f"/番茄小说 榜单 {title} {label}" for label in genders)
            )
        return Page(
            "请选择公开榜单：\n"
            + "\n".join(f"/番茄小说 榜单 {label}" for label in ranks)
        )
    _, rank_label, gender_label, *categories = parts
    if rank_label not in ranks or gender_label not in genders:
        return Page(_HELP)
    gender = cast("RankGender", genders[gender_label])
    rank_type = cast("RankType", ranks[rank_label])
    public = (await provider.list_rank_categories()).get(gender, [])
    if not public:
        return Page("没有找到公开榜单分类。")
    query = categories[0] if categories else ""
    category = next(
        (item for item in public if query in {item.name, item.category_id}), None
    )
    if category is None:
        prefix = "找到这些公开分类：" if not query else "未找到该分类，可以选："
        names = "、".join(" ".join(item.name.split()) for item in public)
        return Page(
            prefix
            + names[:1200]
            + f"\n请选择：/番茄小说 榜单 {rank_label} {gender_label} 分类名"
        )
    if not await allowed():
        raise TelegramOutboundAuthorizationError
    books = await provider.list_rank_books(
        gender=gender, rank_type=rank_type, category_id=category.category_id
    )
    return book_page(books, ranked=True) if books else Page("该榜单暂时没有公开书籍。")


async def _origin(
    bot: Bot, event: GroupMessageEvent | PrivateMessageEvent, incoming: IncomingMessage
) -> Origin | None:
    try:
        async with get_session() as db:
            user, group = await command_storage_ids(
                CommandActor(incoming.sender, incoming.chat),
                db,
            )
    except SkippedException:
        return None
    return Origin(
        TelegramQueueTarget(bot.self_id, incoming.sender.platform_id),
        user,
        group,
        event.chat.id,
    )


def _reference(query: str) -> str | None:
    """Reuse QQ parsing, never pass a user-provided URL to the transport."""
    try:
        kind, number = parse_source(query)
    except ValueError:
        return None
    if not re.fullmatch("[0-9]{6,32}", number):
        return None
    return number if kind == "page" else f"{BASE_URL}/reader/{number}"


async def _direct_page(
    provider: FanqieProvider,
    ref: str,
    allowed: Callable[[], Awaitable[bool]],
) -> Page:
    if not await allowed():
        raise TelegramOutboundAuthorizationError
    book = await provider.resolve_book_reference(ref)
    if ref.isdigit() and book.book_id != ref:
        raise ValueError
    menu = book_page([book])
    if not isinstance(menu.choice, tuple):
        return menu
    return await range_page(provider, menu.choice[0], allowed)


async def _catalog(  # noqa: PLR0911 - distinct read, choice and rejection prompts
    event: GroupMessageEvent | PrivateMessageEvent,
    bot: Bot,
    origin: Origin,
    query: str,
    allowed: Callable[[], Awaitable[bool]],
) -> Page:
    if not query or len(query) > _QUERY_LIMIT or not query.isprintable():
        return Page(_HELP)
    ref = _reference(query)
    if not ref and ("/" in query or "\\" in query or "www." in query.casefold()):
        return Page(_HELP)
    if isinstance(event, GroupMessageEvent) and download_command(query):
        return Page("群里请用 /番茄小说 排队 书籍ID 1-10，成品只私发本人。")
    try:
        async with FanqieProvider(config) as provider:
            if choice_command(query):
                return await choose(
                    origin, event, bot, query, provider, allowed=allowed
                )
            forget(origin)
            if ref:
                return await _direct_page(provider, ref, allowed)
            if query.split(maxsplit=1)[0] in {"榜单", "排行榜"}:
                return await _rank(provider, query, allowed)
            keyword, order = _parse_search_input(query)
            if not keyword:
                return Page(_HELP)
            return book_page(await provider.search(keyword, order=order))
    except (FanqieProviderError, ValueError):
        return Page("番茄公开目录暂不可用，未提交任务，请稍后重试。")


async def _browse(
    event: GroupMessageEvent | PrivateMessageEvent,
    bot: Bot,
    incoming: IncomingMessage,
    argument: str,
    allowed: Callable[[], Awaitable[bool]],
) -> None:
    origin = await _origin(bot, event, incoming)
    if origin is None:
        return

    async def current() -> bool:
        return await allowed() and origin == await _origin(bot, event, incoming)

    try:
        page = await _catalog(event, bot, origin, argument, current)
        receipt: str | int | None
        if isinstance(event, GroupMessageEvent):
            if not isinstance(bot.adapter, Adapter):
                return
            receipt = await bot.adapter.send_guarded_group_agent_text(
                bot,
                chat_id=event.chat.id,
                text=page.text,
                before_attempt=current,
                verify_sent_text=True,
            )
        else:
            receipt = await TelegramTextOutbound(bot).send_guarded_private_text(
                OutboundText(incoming.chat, page.text),
                before_attempt=current,
            )
        if page.choice and await current():
            remember(origin, page, receipt)
    except TelegramOutboundAuthorizationError:
        forget(origin)


@_matcher.handle()
async def _handle(event: PrivateMessageEvent, bot: Bot) -> None:
    request = _request(event, bot)
    if request is None:
        return
    incoming, argument = request

    async def allowed() -> bool:
        return await _allowed(bot, incoming)

    if not await allowed():
        return
    if queue_or_status_command(argument):
        reply = await telegram_queue_command(bot, incoming, argument, allowed)
    elif download_command(argument):
        reply = await send_public_chapters(bot, event, argument, allowed)
        if reply is None:
            return
    else:
        await _browse(event, bot, incoming, argument, allowed)
        return
    try:
        await TelegramTextOutbound(bot).send_guarded_private_text(
            OutboundText(incoming.chat, reply), before_attempt=allowed
        )
    except TelegramOutboundAuthorizationError:
        return


def _group_request(
    event: GroupMessageEvent,
    bot: Bot,
) -> tuple[IncomingMessage, str] | None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.manage import (
        _original,
    )

    if (
        not telegram_group_queue_enabled()
        or not isinstance(bot.adapter, Adapter)
        or not bot.adapter.allows_group_dialogue(bot, event.chat.id)
        or event.sender_chat is not None
        or event.from_.is_bot
        or getattr(event, "edit_date", None) is not None
        or (incoming := _original(event)) is None
    ):
        return None
    argument = _argument(incoming, bot)
    if argument is not None:
        return incoming, argument
    return None


def _group_matches(event: GroupMessageEvent, bot: Bot) -> bool:
    return _group_request(event, bot) is not None


_group_matcher = on_message(
    rule=Rule(_group_matches),
    priority=3,
    block=True,
    state={_GROUP_ROUTE_KEY: True},
)


@_group_matcher.handle()
async def _handle_group(event: GroupMessageEvent, bot: Bot) -> None:
    request = _group_request(event, bot)
    if request is None or not isinstance(bot.adapter, Adapter):
        return
    incoming, argument = request
    target = TelegramQueueTarget(bot.self_id, incoming.sender.platform_id)

    async def allowed() -> bool:
        if _group_request(event, bot) is None:
            return False
        async with get_session() as db:
            try:
                user, group = await command_storage_ids(
                    CommandActor(incoming.sender, incoming.chat),
                    db,
                )
            except SkippedException:
                return False
            return group is not None and await telegram_queue_allowed(
                db,
                target,
                user,
                group_id=group,
                bot=bot,
            )

    if not await allowed():
        return
    if not queue_or_status_command(argument):
        await _browse(event, bot, incoming, argument, allowed)
        return
    reply = await telegram_queue_command(bot, incoming, argument, allowed)
    try:
        await bot.adapter.send_guarded_group_agent_text(
            bot,
            chat_id=event.chat.id,
            text=reply,
            before_attempt=allowed,
        )
    except TelegramOutboundAuthorizationError:
        return
