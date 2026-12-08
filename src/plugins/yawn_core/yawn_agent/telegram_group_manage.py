"""Telegram binds verified native identities and effects to QQ's shared moderation."""

import os
import time
from dataclasses import dataclass
from typing import Any, Literal

from nonebot import on_message
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot.adapters.telegram.model import ChatPermissions
from nonebot.matcher import Matcher
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session

from src.plugins.yawn_core.command_catalog import (
    CommandSpec,
    PluginCommandGroup,
    register_command_group,
)
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import IncomingMessage, OutboundText
from src.plugins.yawn_core.platform.telegram import (
    TelegramTextOutbound,
    incoming_from_telegram,
    native_message_from_telegram,
    parse_telegram_command,
)
from src.plugins.yawn_core.session_interaction import is_cancel
from src.plugins.yawn_core.superuser import is_superuser
from src.plugins.yawn_core.telegram_group import _GROUP_ROUTE_KEY
from src.yawn_telegram_adapter import Adapter

from . import group_manage
from .telegram_group_capture import _allowed_member, _mapped_user, group_agent_admission

_SOURCE = "telegram_group"
_PENDING = "telegram_group_manage_confirmation"
_NAMES = {
    "群改名": "先预览新群名，再由本人确认修改当前群",
    "群禁言": "回复普通成员的群消息，确认后限时禁言（分钟）",
}
_SWITCH = "TELEGRAM_GROUP_MANAGE"
_FAILED = "Telegram 未确认操作成功。"
# Beyond 366 days Telegram treats until_date as permanent. Never offer a permanent mute.
_MAX_MINUTES = 365 * 24 * 60
register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_core.yawn_agent.telegram_group_manage",
        display_name="Telegram 群管代办",
        entrypoint="群改名",
        get_available_commands=lambda _: (
            tuple(_NAMES) if os.getenv(_SWITCH) == "1" else ()
        ),
        commands=tuple(
            CommandSpec(
                name,
                desc,
                scope="group",
                permission="group_admin",
                help_section="admin",
                platforms=frozenset({Platform.TELEGRAM}),
            )
            for name, desc in _NAMES.items()
        ),
    )
)


@dataclass(frozen=True, slots=True)
class _Request:
    action: Literal["rename", "mute"]
    argument: str
    native_target: int | None = None


@dataclass(slots=True)
class _Preview:
    scope: tuple[str, int, int]
    keys: tuple[int, int, int]
    message: int
    request: _Request
    confirmation: str
    target_key: int | None
    expires: float
    consumed: bool = False


def _original(event: GroupMessageEvent) -> IncomingMessage | None:
    native = native_message_from_telegram(event)
    if (
        event.forward_date is not None
        or event.forward_from is not None
        or event.forward_from_chat is not None
        or event.forward_sender_name
        or event.via_bot is not None
        or event.has_protected_content
        or (native is not None and native.forward_origin is not None)
    ):
        return None
    return incoming_from_telegram(event)


def _command(bot: Bot, event: GroupMessageEvent) -> tuple[str, str] | None:
    if os.getenv(_SWITCH) != "1":
        return None
    incoming = _original(event)
    parsed = parse_telegram_command(incoming.text, bot.username) if incoming else None
    return parsed if parsed and parsed[0][1:] in _NAMES else None


def _matches(bot: Bot, event: GroupMessageEvent) -> bool:
    return _command(bot, event) is not None


_commands = on_message(
    rule=Rule(_matches), priority=3, block=True, state={_GROUP_ROUTE_KEY: True}
)


async def _admission(
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    session: async_scoped_session,
) -> tuple[int, int, int] | None:
    if (
        os.getenv(_SWITCH) != "1"
        or not group_manage.enabled()
        or not isinstance(bot.adapter, Adapter)
        or not bot.adapter.allows_group_dialogue(bot, event.chat.id)
    ):
        return None
    admitted = await group_agent_admission(session, incoming, bot_id=int(bot.self_id))
    return admitted[:3] if admitted is not None else None


@dataclass(slots=True)
class _Native:
    bot: Bot
    event: GroupMessageEvent
    incoming: IncomingMessage
    session: async_scoped_session
    keys: tuple[int, int, int]
    request: _Request

    async def role(self, uid: int) -> str | None:
        member = await self.bot.get_chat_member(chat_id=self.event.chat.id, user_id=uid)
        if member.user.id == uid:
            if member.status == "creator":
                return "owner"
            if member.status == "administrator" and (
                member.can_change_info
                if self.request.action == "rename"
                else member.can_restrict_members
            ):
                return "admin"
        return None

    async def access(self) -> group_manage.Access:
        user, group, _ = self.keys
        policy = group_manage.policy_for(group)
        if not policy["enabled"]:
            raise group_manage.ManageError("本群已关闭群管代办。")
        actor = await self.role(self.event.from_.id)
        if actor is None:
            raise group_manage.ManageError("你不是有权执行该操作的本群群主或管理员。")
        bot_role = await self.role(int(self.bot.self_id))
        if bot_role is None:
            msg = "Bot 不是本群管理员，或缺少执行该操作需要的权限。"
            raise group_manage.ManageError(msg)
        return group_manage.Access(group, user, actor, bot_role, policy, native=self)

    async def still_enrolled(self) -> None:
        if (
            await _admission(self.bot, self.event, self.incoming, self.session)
        ) != self.keys:
            msg = "本群 Agent 授权已变更，没有执行操作。"
            raise group_manage.ManageError(msg)

    async def rename(self, title: str) -> None:
        await self.still_enrolled()
        if not await self.bot.set_chat_title(chat_id=self.event.chat.id, title=title):
            raise group_manage.ManageError(_FAILED)

    async def member(self) -> dict[str, Any]:
        uid = self.request.native_target
        if (
            uid is None
            or uid == self.event.from_.id
            or uid == int(self.bot.self_id)
            or self.event.chat.type != "supergroup"
        ):
            msg = "请在超级群回复一位其他普通成员的原消息，使用 /群禁言 分钟数。"
            raise group_manage.ManageError(msg)
        if group_manage.protect_superusers() and is_superuser(uid, Platform.TELEGRAM):
            msg = "不能通过 Bot 处置维护者。"
            raise group_manage.ManageError(msg)
        key = await _mapped_user(self.session, str(uid))
        if key is None or not await _allowed_member(self.session, self.keys[1], key):
            msg = "目标不是已登记并允许群 Agent 的本群成员。"
            raise group_manage.ManageError(msg)
        member = await self.bot.get_chat_member(chat_id=self.event.chat.id, user_id=uid)
        if member.user.id != uid or member.user.is_bot or member.status != "member":
            msg = "只允许禁言本群普通成员；不会覆盖已有处罚或处置管理员。"
            raise group_manage.ManageError(msg)
        return {"user_id": key, "display_id": uid, "name": "群成员"}

    async def mute(self, target_key: int, minutes: int) -> None:
        # Keep non-message rights at the current group defaults, never grant new ones.
        info = await self.bot.get_chat(chat_id=self.event.chat.id)
        if (
            info.id != self.event.chat.id
            or info.type != "supergroup"
            or info.permissions is None
        ):
            raise group_manage.ManageError("无法确认当前超级群的默认权限，没有禁言。")
        perms = info.permissions
        permissions = ChatPermissions(
            can_send_messages=False,
            can_change_info=perms.can_change_info,
            can_invite_users=perms.can_invite_users,
            can_pin_messages=perms.can_pin_messages,
            can_manage_topics=perms.can_manage_topics,
        )
        # Do not overwrite an intervening restriction or promotion.
        member = await self.member()
        if member["user_id"] != target_key or not 0 < minutes <= _MAX_MINUTES:
            raise group_manage.ManageError("目标身份或禁言时长不符，没有禁言。")
        await self.still_enrolled()
        if not await self.bot.restrict_chat_member(
            chat_id=self.event.chat.id,
            user_id=member["display_id"],
            permissions=permissions,
            until_date=int(time.time()) + minutes * 60,
            use_independent_chat_permissions=True,
        ):
            raise group_manage.ManageError(_FAILED)


async def _handle_request(  # noqa: PLR0911 - preview and confirmation share authorization
    native: _Native,
    matcher: Matcher,
    preview: _Preview | None,
) -> str:
    request = native.request
    try:
        access = await native.access()
        raw = (
            {"text": request.argument}
            if request.action == "rename"
            else {"minutes": request.argument}
        )
        summary, args = await group_manage.describe(
            access, request.action, raw, native.event.chat.title or "本群"
        )
        if request.action == "mute" and (
            not request.argument or args["minutes"] > _MAX_MINUTES
        ):
            raise group_manage.ManageError("请指定有效的有限分钟数，不支持永久禁言。")  # noqa: TRY301
    except (group_manage.ManageError, TelegramAdapterException, ValueError) as exc:
        reason = (
            str(exc)
            if isinstance(exc, group_manage.ManageError)
            else "暂时无法向 Telegram 确认本群管理权限。"
        )
        group_manage.deny(
            native.keys[1], native.keys[0], request.action, _SOURCE, reason
        )
        return reason
    if preview is None:
        confirmation = (
            f"确认改名为 {args['name']}"
            if request.action == "rename"
            else f"确认禁言 {request.native_target} {args['minutes']}分钟"
        )
        event = native.event
        matcher.state[_PENDING] = _Preview(
            (native.bot.self_id, event.chat.id, event.from_.id),
            native.keys,
            event.message_id,
            request,
            confirmation,
            args.get("target_id"),
            time.monotonic() + group_manage.confirm_seconds(),
        )
        return f"{summary}？请本人另发「{confirmation}」，或发送「取消」。"
    if args.get("target_id") != preview.target_key:
        reason = "目标身份已变化，没有执行操作。"
        group_manage.deny(
            native.keys[1], native.keys[0], request.action, _SOURCE, reason
        )
        return reason
    try:
        result = await group_manage.execute(
            access, request.action, args, source=_SOURCE
        )
    except group_manage.ManageError as exc:
        if exc.code == "quota_exceeded":
            group_manage.deny(
                native.keys[1], native.keys[0], request.action, _SOURCE, str(exc)
            )
        if exc.code == "tool_failed":
            return _FAILED
        return str(exc)
    if request.action == "rename":
        return f"本群已改名为「{result['group_name']}」。"
    return f"已在本群禁言成员 {request.native_target} {result['minutes']} 分钟。"


async def _run(  # noqa: PLR0913 - matcher inputs plus pending request
    bot: Bot,
    event: GroupMessageEvent,
    session: async_scoped_session,
    matcher: Matcher,
    request: _Request,
    *,
    preview: _Preview | None = None,
) -> str:
    incoming = _original(event)
    keys = await _admission(bot, event, incoming, session) if incoming else None
    if (
        incoming is None
        or keys is None
        or (preview is not None and preview.keys != keys)
    ):
        return "本群未对你开放 Agent 群管，或启动自检未通过；未修改群设置。"
    return await _handle_request(
        _Native(bot, event, incoming, session, keys, request), matcher, preview
    )


@_commands.handle()
async def prepare(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session, matcher: Matcher
) -> None:
    parsed = _command(bot, event)
    incoming = _original(event)
    if incoming is None or parsed is None:
        return
    if parsed[0] == "/群改名":
        request = _Request("rename", parsed[1])
    else:
        quoted = event.reply_to_message
        target = (
            quoted.from_.id
            if isinstance(quoted, GroupMessageEvent)
            and quoted.chat.id == event.chat.id
            and _original(quoted) is not None
            else None
        )
        request = _Request("mute", parsed[1], target)
    text = await _run(bot, event, session, matcher, request)
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))
    if _PENDING not in matcher.state:
        await matcher.finish()


@_commands.got("moderation_confirmation")
async def confirm(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session, matcher: Matcher
) -> None:
    proposal: _Preview = matcher.state[_PENDING]
    incoming = _original(event)
    if (
        incoming is None
        or proposal.consumed
        or proposal.expires <= time.monotonic()
        or (bot.self_id, event.chat.id, event.from_.id) != proposal.scope
        or event.message_id <= proposal.message
    ):
        matcher.block = False
        return
    if is_cancel(incoming.text):
        proposal.consumed = True
        text = "已取消，没有执行操作。"
    elif incoming.text.strip() == proposal.confirmation:
        proposal.consumed = True
        text = await _run(
            bot, event, session, matcher, proposal.request, preview=proposal
        )
    else:
        matcher.block = False
        return
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))
