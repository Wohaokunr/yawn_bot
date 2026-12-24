"""Telegram binds verified native identities and effects to QQ's shared moderation."""

import os
import time
from dataclasses import dataclass, replace
from typing import Any

from nonebot import on_message
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot.adapters.telegram.model import ChatPermissions
from nonebot.matcher import Matcher
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session
from sqlalchemy.ext.asyncio import AsyncSession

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
from src.plugins.yawn_core.yawn_agent.group import group_manage
from src.plugins.yawn_core.yawn_agent.memory.hygiene import (
    contains_pii,
    looks_like_instruction,
)
from src.plugins.yawn_core.yawn_agent.tools.registry import allowlist_covers
from src.yawn_telegram_adapter import Adapter

from . import defaults as telegram_group_defaults
from .capture import _allowed_member, _mapped_user, group_agent_admission
from .notices import TOOL_FOR_ACTION, TelegramNotices

_SOURCE = "telegram_group"
_PENDING = "telegram_group_manage_confirmation"
_NAMES = {
    "群改名": "先预览新群名，再由本人确认修改当前群",
    "群禁言": "回复普通成员的群消息，确认后限时禁言（分钟）",
    "群解禁": "取消本 Bot 在当前超级群施加的限时禁言",
    "群移出": "移出回复中的普通成员，不阻止其重新加入",
    "群头衔": "修改回复中的、由此 Bot 可编辑的管理员头衔",
    "群撤回": "撤回引用的、由这个 Bot 发到当前群的消息",
}
_SWITCH = "TELEGRAM_GROUP_MANAGE"
_NATIVE_ACTIONS = frozenset(
    {
        "rename", "mute", "unmute", "kick", "recall", "title", "announce",
        "delete_notice", "whole_mute",
    }
)
_FAILED = "Telegram 未确认操作成功。"
_OWN_MESSAGE = "请引用同一群中这个 Bot 的原消息。"
_MAX_NATIVE_TITLE = 16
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
    action: str
    argument: str
    native_target: int | None = None
    native_message: int | None = None
    pinned: bool = False
    agent_tool: str | None = None
    defaults: telegram_group_defaults.Defaults | None = None
    message_expires: int | None = None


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
    session: AsyncSession | async_scoped_session,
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


async def native_group_role(bot: Bot, chat: int, uid: int, action: str) -> str | None:
    member = await bot.get_chat_member(chat_id=chat, user_id=uid)
    if member.user.id == uid:
        if member.user.is_bot != (uid == int(bot.self_id)):
            return None
        if member.status == "creator":
            return "owner"
        if member.status == "administrator":
            rights = {
                "rename": member.can_change_info,
                "title": member.can_promote_members,
                "recall": member.can_delete_messages,
                "announce": True,  # Only pinning needs the separate Telegram right.
                "pin_notice": member.can_pin_messages,
                "delete_notice": member.can_delete_messages,
                "mute": member.can_restrict_members,
                "whole_mute": member.can_restrict_members,
                "unmute": member.can_restrict_members,
                "kick": member.can_restrict_members,
            }
            if rights.get(action):
                return "admin"
    return None


@dataclass(slots=True)
class _Native:
    @property
    def supported_actions(self) -> frozenset[str]:
        return _NATIVE_ACTIONS

    bot: Bot
    event: GroupMessageEvent
    incoming: IncomingMessage
    session: AsyncSession | async_scoped_session
    keys: tuple[int, int, int]
    request: _Request

    async def role(self, uid: int) -> str | None:
        action = (
            "pin_notice"
            if self.request.action == "announce" and self.request.pinned
            else self.request.action
        )
        return await native_group_role(self.bot, self.event.chat.id, uid, action)

    async def access(self) -> group_manage.Access:
        user, group, _ = self.keys
        policy = group_manage.policy_for(group, strict=True)
        if not policy["enabled"]:
            raise group_manage.ManageError("本群已关闭群管代办。")
        actor = await self.role(self.event.from_.id)
        if actor is None:
            raise group_manage.ManageError("你不是有权执行该操作的本群群主或管理员。")
        bot_role = await self.role(int(self.bot.self_id))
        if bot_role is None:
            msg = "Bot 不是本群管理员，或缺少执行该操作需要的权限。"
            raise group_manage.ManageError(msg)
        access = group_manage.Access(group, user, actor, bot_role, policy, native=self)
        tool = self.request.agent_tool or TOOL_FOR_ACTION.get(self.request.action)
        if tool is not None:
            from src.plugins.yawn_core.data_models.group_agent_config import (
                GroupAgentConfig,
            )

            cfg = await self.session.get(
                GroupAgentConfig, group, populate_existing=True
            )
            if cfg is None or not allowlist_covers(tool, set(cfg.tool_allowlist or ())):
                msg = "此操作不在本群 Agent 工具白名单中，未修改本群。"
                raise group_manage.ManageError(msg)
        if self.request.action in TOOL_FOR_ACTION:
            adapter = self.bot.adapter
            if not isinstance(adapter, Adapter):
                msg = "当前 Telegram 适配器不可用。"
                raise group_manage.ManageError(msg)
            access.notices = TelegramNotices(
                self.bot,
                adapter,
                self.event.chat.id,
                group,
                self.event.message_id,
                self.action_allowed,
            )
        return access

    async def action_allowed(self) -> bool:
        from nonebot_plugin_orm import get_session

        async with get_session() as fresh:
            current = replace(self, session=fresh)
            try:
                await current.still_enrolled()
                access = await current.access()
                return (
                    group_manage.action_block_reason(access, self.request.action)
                    is None
                )
            except (group_manage.ManageError, TelegramAdapterException, ValueError):
                return False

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
        action = self.request.action
        eligible = member.status == "member"
        if action == "title":
            eligible = member.status == "administrator" and member.can_be_edited
        if action == "unmute":
            eligible = _still_own_mute(
                self.bot.self_id, self.event.chat.id, uid, member,
            )
        if member.user.id != uid or member.user.is_bot or not eligible:
            msg = {
                "title": "只能给此 Bot 有权编辑的群管理员设头衔。",
                "unmute": "只可解除本 Bot 已确认、仍未变更的本群禁言。",
            }.get(action, "只允许处置本群普通成员；不会覆盖已有处罚或处置管理员。")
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
        expiry = int(time.time()) + minutes * 60
        if not await self.bot.restrict_chat_member(
            chat_id=self.event.chat.id,
            user_id=member["display_id"],
            permissions=permissions,
            until_date=expiry,
            use_independent_chat_permissions=True,
        ):
            raise group_manage.ManageError(_FAILED)

        key = (self.bot.self_id, self.event.chat.id, member["display_id"])
        for old in [
            key for key, (until, _) in _own_mutes.items() if until <= time.time()
        ]:
            del _own_mutes[old]
        _own_mutes[key] = (expiry, _permitted_rights(permissions))

    async def apply(self, action: str, args: dict[str, Any]) -> None:  # noqa: C901, PLR0912
        if action != self.request.action:
            raise group_manage.ManageError("群管操作已变更。")
        chat = self.event.chat.id
        if action == "whole_mute":
            expected = self.request.defaults
            if expected is None or expected.enable is not args["enable"]:
                raise group_manage.ManageError("未核对群权限预览。")
            await telegram_group_defaults.apply(
                self.bot, chat, self.keys[1], expected, self.action_allowed,
            )
            return
        if action == "recall":
            if self.request.native_target is not None:
                member = await self.member()
                if (
                    member["user_id"] != args.get("target_id")
                    or (self.request.message_expires or 0) <= time.time()
                    or not await self.action_allowed()
                ):
                    raise group_manage.ManageError("成员或授权已变更，或原消息已过期。")
            if (
                not self.request.native_message
                or str(self.request.native_message) != args["message_id"]
            ):
                raise group_manage.ManageError(_OWN_MESSAGE)
            await self.still_enrolled()
            ok = await self.bot.delete_message(
                chat_id=chat, message_id=self.request.native_message
            )
        else:
            member = await self.member()
            uid = member["display_id"]
            if member["user_id"] != args["target_id"]:
                raise group_manage.ManageError("成员身份已更改。")
            await self.still_enrolled()
            if action == "title":
                title = args["title"]
                if len(title) > _MAX_NATIVE_TITLE:
                    msg = "Telegram 管理员头衔最多 16 个字符。"
                    raise group_manage.ManageError(msg)
                ok = await self.bot.set_chat_administrator_custom_title(
                    chat_id=chat, user_id=uid, custom_title=title
                )
            elif action == "kick":
                # Default unban removes a present member without banning re-entry.
                ok = await self.bot.unban_chat_member(
                    chat_id=chat, user_id=uid, only_if_banned=False
                )
            elif action == "unmute":
                info = await self.bot.get_chat(chat_id=chat)
                if (
                    info.id != chat
                    or info.type != "supergroup"
                    or info.permissions is None
                ):
                    raise group_manage.ManageError("无法确认本群默认权限，未解除禁言。")
                await self.member()
                await self.still_enrolled()
                ok = await self.bot.restrict_chat_member(
                    chat_id=chat,
                    user_id=uid,
                    permissions=info.permissions,
                    use_independent_chat_permissions=True,
                )
                if ok:
                    _own_mutes.pop((self.bot.self_id, chat, uid), None)
            else:
                raise group_manage.ManageError("不支持的群管操作。")
        if not ok:
            raise group_manage.ManageError(_FAILED)


def _permitted_rights(permissions: object) -> frozenset[str]:
    return frozenset(
        name
        for name in ChatPermissions.model_fields
        if getattr(permissions, name, False) is True
    )


_own_mutes: dict[tuple[str, int, int], tuple[int, frozenset[str]]] = {}


_MUTE_VIEW_LIMIT = 8


def _still_own_mute(bot_id: str, chat: int, uid: int, member: Any) -> bool:
    saved = _own_mutes.get((bot_id, chat, uid))
    return bool(
        member.status == "restricted"
        and member.user.id == uid
        and not member.user.is_bot
        and member.is_member
        and not member.can_send_messages
        and saved is not None
        and saved[0] == member.until_date
        and saved[0] > time.time()
        and saved[1] == _permitted_rights(member)
    )


async def list_native_mutes(native: _Native) -> list[dict[str, Any]]:
    """Read only the current Bot's live, unchanged restrictions in this chat."""
    bot = native.bot
    chat = native.event.chat.id
    now = time.time()
    candidates = sorted(
        (expiry, uid) for (bid, cid, uid), (expiry, _) in _own_mutes.items()
        if (bid, cid) == (bot.self_id, chat) and expiry > now
    )
    rows = []
    for expiry, uid in candidates[:_MUTE_VIEW_LIMIT]:
        user = await _mapped_user(native.session, str(uid))
        if user is None or not await _allowed_member(
            native.session, native.keys[1], user,
        ):
            continue
        try:
            member = await bot.get_chat_member(chat_id=chat, user_id=uid)
        except TelegramAdapterException:
            continue
        if not _still_own_mute(bot.self_id, chat, uid, member):
            continue
        name = " ".join(
            f"{member.user.first_name} {member.user.last_name or ''}".split()
        )[:64]
        if name and not contains_pii(name) and not looks_like_instruction(name):
            rows.append({"nickname": name, "shut_up_timestamp": expiry})
    return rows


def _request_args(request: _Request) -> dict[str, Any]:
    if request.action == "announce":
        return {"content": request.argument, "pinned": request.pinned}
    if request.action == "delete_notice":
        return {"notice_id": request.argument}
    if request.action in {"rename", "title"}:
        return {"text": request.argument}
    if request.action == "mute":
        return {"minutes": request.argument}
    if request.action == "whole_mute":
        if request.argument not in {"on", "off"}:
            raise group_manage.ManageError("请明确开启或关闭全员禁言。")
        return {"enable": request.argument == "on"}
    if request.action == "recall" and request.native_message is None:
        raise group_manage.ManageError(_OWN_MESSAGE)
    return (
        {
            "message_id": str(request.native_message),
            "member_reply": request.native_target is not None,
        }
        if request.action == "recall"
        else {}
    )


def _confirmation(request: _Request, args: dict[str, Any]) -> str:  # noqa: PLR0911
    if request.action == "announce":
        return "确认发布公告"
    if request.action == "delete_notice":
        return f"确认删除公告 {request.argument}"
    if request.action == "rename":
        return f"确认改名为 {args['name']}"
    if request.action == "mute":
        return f"确认禁言 {request.native_target} {args['minutes']}分钟"
    if request.action == "title":
        return f"确认头衔 {request.native_target} {args['title']}".rstrip()
    if request.action == "whole_mute":
        return "确认开启全员禁言" if args["enable"] else "确认关闭全员禁言"
    if request.action == "recall":
        return f"确认撤回 {request.native_message}"
    verb = "移出" if request.action == "kick" else "解禁"
    return f"确认{verb} {request.native_target}"


async def _handle_request(  # noqa: C901, PLR0911, PLR0912 - preview and confirmation share authorization
    native: _Native,
    state: dict[str, Any],
    preview: _Preview | None,
) -> str:
    request = native.request
    try:
        access = await native.access()
        raw = _request_args(request)
        summary, args = await group_manage.describe(
            access, request.action, raw, native.event.chat.title or "本群"
        )
        if request.action == "whole_mute":
            if preview is None:
                defaults = await telegram_group_defaults.plan(
                    native.bot, native.event.chat.id, native.keys[1],
                    enable=args["enable"],
                )
                request = replace(request, defaults=defaults)
            summary += "（只改普通成员默认发言权限；关闭时仅恢复本 Bot 保存的原权限）"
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
        confirmation = _confirmation(request, args)
        event = native.event
        state[_PENDING] = _Preview(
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
    if request.action == "announce":
        suffix = (
            "，已置顶"
            if result["pinned"]
            else ("，未确认置顶" if request.pinned else "")
        )
        if not result["indexed"]:
            suffix = "；回执未能保存，无法从本 Bot 的列表管理，请勿重复发布"
        return f"公告已发布（{result['notice_id']}）{suffix}。"
    if request.action == "delete_notice" and not result["index_removed"]:
        return "Telegram 已删除该公告；本地回执未能更新，列表可能暂时仍显示它。"
    if request.action == "rename":
        return f"本群已改名为「{result['group_name']}」。"
    if request.action != "mute":
        return f"已完成：{summary}。"
    return f"已在本群禁言成员 {request.native_target} {result['minutes']} 分钟。"


async def _run(  # noqa: PLR0913 - matcher inputs plus pending request
    bot: Bot,
    event: GroupMessageEvent,
    session: AsyncSession | async_scoped_session,
    state: dict[str, Any],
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
        _Native(bot, event, incoming, session, keys, request), state, preview
    )


def _from_command(
    bot: Bot, event: GroupMessageEvent, command: str, argument: str
) -> _Request:
    action = {
        "/群改名": "rename",
        "/群禁言": "mute",
        "/群解禁": "unmute",
        "/群移出": "kick",
        "/群头衔": "title",
        "/群撤回": "recall",
        "/撤回成员消息": "recall",
        "/全员禁言": "whole_mute",
        "/群公告": "announce",
        "/删群公告": "delete_notice",
    }[command]
    if action in {"rename", "announce", "delete_notice", "whole_mute"}:
        return _Request(action, argument)
    quote = event.reply_to_message
    if not isinstance(quote, GroupMessageEvent) or quote.chat.id != event.chat.id:
        return _Request(action, argument)
    if command == "/撤回成员消息":
        expires = quote.date + 48 * 60 * 60
        if (
            _original(quote) is None
            or not 0 < quote.message_id < event.message_id
            or not quote.date <= time.time() < expires
            or getattr(quote, "edit_date", None) is not None
        ):
            return _Request(action, argument)
        return _Request(
            action, argument, quote.from_.id, quote.message_id, message_expires=expires,
        )
    if action == "recall":
        native = native_message_from_telegram(quote)
        own = (
            quote.from_.is_bot
            and quote.from_.id == int(bot.self_id)
            and quote.via_bot is None
            and quote.sender_chat is None
            and not quote.forward_date
            and quote.forward_from is None
            and quote.forward_from_chat is None
            and not quote.forward_sender_name
            and (native is None or not native.forward_origin)
        )
        return _Request(
            action, argument, native_message=quote.message_id if own else None
        )
    return _Request(action, argument, quote.from_.id if _original(quote) else None)


@_commands.handle()
async def prepare(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session, matcher: Matcher
) -> None:
    parsed = _command(bot, event)
    incoming = _original(event)
    if incoming is None or parsed is None:
        return
    request = _from_command(bot, event, parsed[0], parsed[1])
    text = await _run(bot, event, session, matcher.state, request)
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
            bot, event, session, matcher.state, proposal.request, preview=proposal
        )
    else:
        matcher.block = False
        return
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))


# The model can create a preview only. Only a new human update, bound to the exact
# receipt and original actor, can confirm it. Separate from QQ chat-state counters.
_model_pending: dict[tuple[str, int, int], tuple[int, _Preview]] = {}
MODEL_COMMANDS = {
    "set_group_name": "/群改名",
    "mute_member": "/群禁言",
    "unmute_member": "/群解禁",
    "kick_member": "/群移出",
    "set_special_title": "/群头衔",
    "recall_bot_message": "/群撤回",
    "recall_message": "/撤回成员消息",
    "set_whole_group_mute": "/全员禁言",
    "create_group_announcement": "/群公告",
    "delete_group_notice": "/删群公告",
}


def _model_request(  # noqa: C901 - one argument contract per native action
    bot: Bot, event: GroupMessageEvent, name: str, args: dict[str, Any]
) -> _Request:
    if name == "set_whole_group_mute":
        if type(args.get("enable")) is not bool:
            raise ValueError("请明确开启或关闭全员禁言。")
        return _Request("whole_mute", "on" if args["enable"] else "off")
    if name == "create_group_announcement":
        from src.plugins.yawn_core.yawn_agent.speech.format import (
            strip_announcement_markup,
        )

        return _Request(
            "announce",
            strip_announcement_markup(args.get("content")),
            pinned=args.get("pinned") is True,
        )
    if name == "delete_group_notice":
        return _Request("delete_notice", str(args.get("notice_id") or "").strip())
    argument = ""
    if name == "mute_member":
        seconds = args.get("duration")
        if type(seconds) is not int or seconds <= 0 or seconds % 60:
            msg = "请指定整分钟的禁言时长，再确认。"
            raise ValueError(msg)
        argument = str(seconds // 60)
    elif name in {"set_group_name", "set_special_title"}:
        argument = args.get(
            "group_name" if name == "set_group_name" else "special_title"
        )
        if type(argument) is not str:
            raise ValueError("未指定文字。")
    elif name == "kick_member" and args.get("reject_add_request"):
        raise ValueError("不能禁止重新加入。")
    request = _from_command(bot, event, MODEL_COMMANDS[name], argument)
    if name == "recall_message" and (
        not request.native_target or args.get("message_id") != request.native_message
    ):
        raise ValueError("只能撤回本次直接回复的本群成员原消息。")
    if name == "recall_bot_message" and (
        not request.native_message
        or args.get("message_id", request.native_message) != request.native_message
    ):
        raise ValueError(_OWN_MESSAGE)
    if request.action not in {"recall", "rename"} and (
        not request.native_target or args.get("user_id") != request.native_target
    ):
        msg = "目标须与本次在同一群中回复的成员一致。"
        raise ValueError(msg)
    return request


def _model_confirmation(bot: Bot, event: GroupMessageEvent) -> bool:
    incoming = _original(event)
    parsed = parse_telegram_command(incoming.text, bot.username) if incoming else None
    return parsed == ("/确认群管", "")


_model_confirm = on_message(
    rule=Rule(_model_confirmation),
    priority=3,
    block=True,
    state={_GROUP_ROUTE_KEY: True},
)


def matches_group_preview(bot: Bot, event: GroupMessageEvent, receipt: int) -> bool:
    quoted = event.reply_to_message
    if not isinstance(quoted, GroupMessageEvent):
        return False
    native_quote = native_message_from_telegram(quoted)
    return not (
        quoted.sender_chat is not None
        or quoted.via_bot is not None
        or quoted.forward_date
        or quoted.forward_from
        or quoted.forward_from_chat
        or quoted.forward_sender_name
        or (native_quote and native_quote.forward_origin)
        or not quoted.from_.is_bot
        or str(quoted.from_.id) != bot.self_id
        or quoted.chat.id != event.chat.id
        or quoted.message_id != receipt
        or event.message_id <= receipt
    )


@_model_confirm.handle()
async def confirm_model_proposal(
    bot: Bot, event: GroupMessageEvent, session: async_scoped_session
) -> None:
    scope = (bot.self_id, event.chat.id, event.from_.id)
    pair = _model_pending.get(scope)
    incoming = _original(event)
    if not pair or incoming is None:
        return
    receipt, item = pair
    if (
        item.expires <= time.monotonic()
        or not matches_group_preview(bot, event, receipt)
    ):
        return
    del _model_pending[scope]
    text = await _run(bot, event, session, {}, item.request, preview=item)
    await TelegramTextOutbound(bot).send_text(OutboundText(incoming.chat, text))
