"""Telegram group UX for the shared group Agent memory services."""

import os
from dataclasses import replace

from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.matcher import Matcher
from nonebot.plugin import on_message
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session
from sqlalchemy import select

from src.plugins.yawn_core.command_catalog import (
    PluginCommandGroup,
    register_command_group,
)
from src.plugins.yawn_core.command_identity import (
    command_storage_ids,
    require_command_actor,
)
from src.plugins.yawn_core.data_models.agent_memory import AgentPrivacy
from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.permission import can_manage_group, check_feature_permission
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    parse_telegram_command,
    resolve_telegram_group_actor,
)
from src.plugins.yawn_core.session_interaction import confirmation_matches, is_cancel
from src.plugins.yawn_core.telegram_group import _GROUP_ROUTE_KEY
from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.retention import (
    telegram_group_compaction_receiver,
)
from src.plugins.yawn_core.yawn_agent.command_definitions import COMMAND_BY_NAME
from src.plugins.yawn_core.yawn_agent.memory.compaction import (
    delete_group_memories,
    list_member_profile,
    list_memories,
    set_member_privacy,
)
from src.plugins.yawn_core.yawn_agent.memory.scope import (
    SCOPED_GROUP_VISIBILITY,
    TelegramMemoryReceiver,
    confirm_memory_members,
    live_group_summaries,
)

from .capture import _mapped_user

_COMMANDS = {
    f"/{name.lower()}": replace(
        COMMAND_BY_NAME[name],
        platforms=frozenset({Platform.TELEGRAM}),
        namespace_path=None,
    )
    for name in ("Agent画像", "Agent记忆", "Agent隐私", "Agent清理")
}
_CONFIRM = {"/agent隐私": "确认退出并删除", "/agent清理": "确认清理"}
_STATE_KEY = "telegram_memory_confirmation"

register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_core.yawn_agent.telegram_memory",
        display_name="Telegram 群 Agent 记忆",
        entrypoint="Agent记忆",
        commands=tuple(_COMMANDS.values()),
    )
)


def _request(bot: Bot, event: GroupMessageEvent) -> tuple[str, str] | None:
    incoming = incoming_from_telegram(event)
    parsed = parse_telegram_command(incoming.text, bot.username) if incoming else None
    return parsed if parsed and parsed[0] in _COMMANDS else None


def _matches(bot: Bot, event: GroupMessageEvent) -> bool:
    return _request(bot, event) is not None


_commands = on_message(
    rule=Rule(_matches), priority=3, block=True, state={_GROUP_ROUTE_KEY: True}
)


async def _send(bot: Bot, event: GroupMessageEvent, text: str) -> None:
    actor = require_command_actor(event)
    await TelegramTextOutbound(bot).send_plain_text_chunks(
        OutboundText(actor.chat, text)
    )


async def _profile(  # noqa: PLR0913, PLR0911 - native receiver and existing UX
    session: async_scoped_session,
    group_id: int,
    user_id: int,
    arg: str,
    *,
    bot: Bot,
    chat_id: int,
) -> str:
    requester = user_id
    if arg:
        if not arg.isascii() or not arg.isdecimal():
            return "用法：/Agent画像 [Telegram 用户 ID]。不带参数时查看自己。"
        target = await session.scalar(
            select(BotUser.user_id)
            .join(UserGroup, UserGroup.user_id == BotUser.user_id)
            .where(
                BotUser.platform == Platform.TELEGRAM.value,
                BotUser.platform_id == arg,
                UserGroup.group_id == group_id,
                UserGroup.is_active.is_(True),
            )
        )
        if target is None:
            return "找不到本群成员。"
        user_id = target
    receiver = None
    if os.getenv("TELEGRAM_GROUP_AGENT_PROFILE_TOOLS") == "1":
        from src.yawn_telegram_adapter import Adapter

        bot_key = await _mapped_user(session, bot.self_id)
        if (
            bot_key is None
            or not isinstance(bot.adapter, Adapter)
            or not bot.adapter.allows_group_dialogue(bot, chat_id)
        ):
            return "当前群未开放这项画像查询。"
        receiver = TelegramMemoryReceiver(group_id, bot_key, int(bot.self_id), chat_id)
        try:
            present = await confirm_memory_members(
                session, bot, receiver, {requester, user_id}
            )
        except PermissionError:
            present = set()
        if {requester, user_id} != present or not bot.adapter.allows_group_dialogue(
            bot, chat_id
        ):
            return "只能查询当前群内已登记且授权的成员。"
    rows = await list_member_profile(session, group_id, user_id, receiver=receiver)
    if rows is None:
        return "该成员已退出 Agent 记忆。"
    if not rows:
        return "本群还没有这位成员的画像。未配置 AI 或消息尚未整理时不会生成画像。"
    return "\n".join(f"- {row.memory_key}: {row.content[:160]}" for row in rows)


async def _privacy(
    session: async_scoped_session, group_id: int, user_id: int, arg: str
) -> str:
    if arg in {"恢复", "optin", "on"}:
        await set_member_privacy(session, group_id, user_id, opted_out=False)
        return "已恢复本群 Agent 记忆，不会恢复已删除的数据。"
    if arg and arg not in {"查看", "show", "status"}:
        return "用法：/Agent隐私 查看|退出|恢复"
    row = await session.get(AgentPrivacy, (group_id, user_id))
    status = "已退出（不保存后续消息）" if row and row.opted_out else "参与中"
    return (
        f"本群 Agent 记忆隐私状态：{status}\n使用 /Agent隐私 退出 或 /Agent隐私 恢复。"
    )


async def _read_or_manage(
    bot: Bot,
    event: GroupMessageEvent,
    session: async_scoped_session,
    matcher: Matcher,
    request: tuple[str, str],
) -> str:
    name, arg = request
    arg = arg.lower().strip()
    actor = (
        await resolve_telegram_group_actor(bot, event)
        if name == "/agent清理"
        else require_command_actor(event)
    )
    if actor is None or (name == "/agent清理" and not can_manage_group(actor)):
        return "仅本群管理员可以清理群记忆。"
    user_id, group_id = await command_storage_ids(actor, session)
    member = await session.get(UserGroup, (group_id, user_id)) if group_id else None
    if group_id is None or member is None or not member.is_active:
        return "找不到你的本群成员记录。"
    if name == "/agent隐私" and arg not in {"退出", "optout", "off"}:
        return await _privacy(session, group_id, user_id, arg)
    if name in _CONFIRM:
        matcher.state[_STATE_KEY] = (name, user_id, group_id, bot.self_id)
        if name == "/agent隐私":
            notes = "退出后不再保存你的消息，并删除本群中与你有关的已保存数据。"
        else:
            notes = "这会删除本群 Agent 的记忆、关系和相关缓存，且不可撤销。"
        return f"{notes}\n请另发「{_CONFIRM[name]}」确认，或发送「取消」。"
    return await _query(
        session, group_id, user_id, name, arg, bot=bot, chat_id=event.chat.id
    )


async def _query(  # noqa: PLR0913 - existing command arguments and Bot identity
    session: async_scoped_session,
    group_id: int,
    user_id: int,
    name: str,
    arg: str,
    *,
    bot: Bot,
    chat_id: int,
) -> str:
    if not await check_feature_permission(user_id, group_id, "group_agent", session):
        return "本群尚未对你开放 Agent 记忆查询。"
    if name == "/agent画像":
        return await _profile(session, group_id, user_id, arg, bot=bot, chat_id=chat_id)
    receiver = await telegram_group_compaction_receiver(session, group_id)
    if receiver is not None and str(receiver.native_bot_id) != bot.self_id:
        receiver = None
    rows = await list_memories(session, group_id, receiver=receiver)
    scoped = [row for row in rows if row.visibility == SCOPED_GROUP_VISIBILITY]
    if scoped and receiver is not None:
        try:
            verified = await live_group_summaries(
                session, bot, receiver, user_id, scoped
            )
        except PermissionError:
            verified = []
        if await telegram_group_compaction_receiver(session, group_id) != receiver:
            verified = []
        safe_ids = {row.id for row in verified}
        rows = [
            row
            for row in rows
            if row.visibility != SCOPED_GROUP_VISIBILITY or row.id in safe_ids
        ]
    return (
        "\n".join(f"- {row.memory_key}: {row.content[:120]}" for row in rows)
        or "本群还没有可查看的记忆；可能尚未整理，或未配置 AI。"
    )


@_commands.handle()
async def _handle(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session, matcher: Matcher
) -> None:
    request = _request(bot, event)
    if request is None:
        return
    reply = await _read_or_manage(bot, event, session, matcher, request)
    await _send(bot, event, reply)
    if _STATE_KEY not in matcher.state:
        await matcher.finish()


@_commands.got("telegram_memory_confirm")
async def _confirm(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session, matcher: Matcher
) -> None:
    pending = matcher.state.get(_STATE_KEY)
    if pending is None or pending[3] != bot.self_id:
        matcher.block = False
        await matcher.finish()
        return
    name, expected_user, expected_group, _ = pending
    value = event.get_plaintext()
    if is_cancel(value):
        await _send(bot, event, "已取消。")
        return
    if not confirmation_matches(value, _CONFIRM[name]):
        matcher.block = False
        await matcher.finish()
        return
    actor = (
        await resolve_telegram_group_actor(bot, event)
        if name == "/agent清理"
        else require_command_actor(event)
    )
    if actor is None or (name == "/agent清理" and not can_manage_group(actor)):
        await _send(bot, event, "当前已无权清理群记忆。")
        return
    user_id, group_id = await command_storage_ids(actor, session)
    if group_id is None or (user_id, group_id) != (expected_user, expected_group):
        return
    if name == "/agent清理":
        count = await delete_group_memories(session, group_id)
        await _send(bot, event, f"已清理本群 {count} 条 Agent 数据。")
        return
    count = await set_member_privacy(session, group_id, user_id, opted_out=True)
    await _send(bot, event, f"已退出本群 Agent 记忆并删除 {count} 条相关数据。")
