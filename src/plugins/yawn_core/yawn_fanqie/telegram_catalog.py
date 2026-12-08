"""Opt-in Telegram private entry to the existing public novel catalog."""

from __future__ import annotations

import os
from typing import cast

from nonebot import on_message
from nonebot.adapters.telegram import Bot  # noqa: TC002 - runtime matcher dependency
from nonebot.adapters.telegram.event import PrivateMessageEvent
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
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed

from .commands import (
    _RANK_GENDER_CHOICES,
    _RANK_TYPE_CHOICES,
    _book_choice_prompt,
    _parse_search_input,
    config,
)
from .provider import FanqieProvider, FanqieServiceUnavailable, RankGender, RankType
from .telegram_download import download_command, send_public_chapters
from .telegram_queue_command import queue_or_status_command, telegram_queue_command

_COMMAND = "/番茄小说"
_HELP = (
    "搜索：/番茄小说 搜索 书名或作者（也可用「搜索最热」或「搜索最新」）。\n"
    "榜单：/番茄小说 榜单 阅读榜 男频 分类（也可用「新书榜」和「女频」）。\n"
    "输入「/番茄小说 榜单 阅读榜 男频」可先查看分类。"
)
_QUERY_LIMIT = 100
_RANK_REQUIRED_WORDS = 3


def _request(
    event: PrivateMessageEvent, bot: Bot
) -> tuple[IncomingMessage, str] | None:
    incoming = incoming_from_telegram(event)
    if incoming is None or incoming.scope != "private" or incoming.forwarded:
        return None
    parsed = parse_telegram_command(incoming.text, bot.username)
    if parsed is not None and parsed[0] == _COMMAND:
        return incoming, parsed[1]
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


async def _rank(provider: FanqieProvider, value: str) -> str:
    parts = value.split(maxsplit=3)
    if len(parts) < _RANK_REQUIRED_WORDS:
        return _HELP
    _, rank_label, gender_label, *categories = parts
    ranks = {label: key for key, label in _RANK_TYPE_CHOICES}
    genders = {label: key for key, label in _RANK_GENDER_CHOICES}
    if rank_label not in ranks or gender_label not in genders:
        return _HELP
    gender = cast("RankGender", genders[gender_label])
    rank_type = cast("RankType", ranks[rank_label])
    public = (await provider.list_rank_categories()).get(gender, [])
    if not public:
        return "没有找到公开榜单分类。"
    query = categories[0] if categories else ""
    category = next(
        (item for item in public if query in {item.name, item.category_id}), None
    )
    if category is None:
        prefix = "找到这些公开分类：" if not query else "未找到该分类，可以选："
        return prefix + "、".join(item.name for item in public)
    books = await provider.list_rank_books(
        gender=gender, rank_type=rank_type, category_id=category.category_id
    )
    return (
        _book_choice_prompt(books, ranked=True, interactive=False)
        if books
        else "该榜单暂时没有公开书籍。"
    )


async def _catalog(query: str) -> str:
    if not query or len(query) > _QUERY_LIMIT:
        return _HELP
    try:
        async with FanqieProvider(config) as provider:
            if query.split(maxsplit=1)[0] == "榜单":
                return await _rank(provider, query)
            keyword, order = _parse_search_input(query)
            if not keyword:
                return _HELP
            results = await provider.search(keyword, order=order)
            return (
                _book_choice_prompt(results, interactive=False)
                if results
                else "没有找到公开书籍，请换个书名或作者名。"
            )
    except (FanqieServiceUnavailable, ValueError):
        return "番茄公开搜索或榜单暂不可用，请稍后重试。"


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
        reply = await _catalog(argument)
    try:
        await TelegramTextOutbound(bot).send_guarded_private_text(
            OutboundText(incoming.chat, reply), before_attempt=allowed
        )
    except TelegramOutboundAuthorizationError:
        return
