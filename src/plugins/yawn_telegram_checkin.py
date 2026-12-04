"""Telegram 私聊签到。群成员关系由平台记录提供，私聊本身不创建群。"""

from nonebot import on_message, require
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session

require("yawn_core")

from .yawn_core import affinity, affinity_store
from .yawn_core.checkin import format_status_reply
from .yawn_core.checkin_service import (
    MAX_BATCH_GROUPS,
    checkin_overview,
    format_batch_reply,
    perform_checkin,
)
from .yawn_core.command_catalog import (
    CommandSpec,
    PluginCommandGroup,
    register_command_group,
)
from .yawn_core.command_identity import command_storage_ids, require_command_actor
from .yawn_core.permission import check_feature_permission, require_feature
from .yawn_core.platform.identity import Platform
from .yawn_core.platform.message import OutboundText
from .yawn_core.platform.telegram import TelegramTextOutbound
from .yawn_core.telegram_private import _parse_private_command

_PLATFORMS = frozenset({Platform.TELEGRAM})
_COMMANDS = {"/签到", "/签到状态"}
_EMPTY = "你目前没有可签到的 Telegram 群。这里只显示你已加入且开启签到的 Telegram 群。"

register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_telegram_checkin",
        display_name="Telegram 签到",
        entrypoint="签到",
        commands=(
            CommandSpec(
                "签到",
                "在已加入的 Telegram 群签到",
                scope="private",
                feature="checkin",
                platforms=_PLATFORMS,
            ),
            CommandSpec(
                "签到状态",
                "查看 Telegram 群的连签和积分",
                scope="private",
                feature="checkin",
                platforms=_PLATFORMS,
                display_level="advanced",
            ),
        ),
    )
)


def _matches(event: PrivateMessageEvent, bot: Bot) -> bool:
    request = _parse_private_command(event, bot)
    return request is not None and request.name in _COMMANDS


_matcher = on_message(rule=Rule(_matches), priority=3, block=True)


@_matcher.handle()
async def _checkin(
    bot: Bot,
    event: PrivateMessageEvent,
    session: async_scoped_session,
    _perm: None = require_feature("checkin"),  # pyright: ignore[reportArgumentType]
) -> None:
    request = _parse_private_command(event, bot)
    if request is None:
        return
    actor = require_command_actor(event)
    user_id, _ = await command_storage_ids(actor, session)
    statuses = await checkin_overview(session, user_id, platform=Platform.TELEGRAM)
    allowed = []
    for row in statuses:
        if await check_feature_permission(user_id, row.group_id, "checkin", session):
            allowed.append(row)
            if request.name == "/签到" and len(allowed) == MAX_BATCH_GROUPS:
                break
    if not allowed:
        text = _EMPTY
    elif request.name == "/签到状态":
        text = format_status_reply(allowed, await affinity.snapshot(session, user_id))
    else:
        results = []
        with affinity_store.user_files(user_id, actor.sender):
            for row in allowed:
                result = await perform_checkin(
                    session, group_id=row.group_id, user_id=user_id
                )
                results.append((row.group_name or "Telegram 群", result))
        await session.commit()
        text = format_batch_reply(results)
    await TelegramTextOutbound(bot).send_text(OutboundText(request.incoming.chat, text))
