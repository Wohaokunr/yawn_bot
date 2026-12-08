"""Human-confirmed private→group posts through the original Agent bridge."""

import os
from dataclasses import dataclass

from nonebot import on_message
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot.rule import Rule
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.command_catalog import (
    CommandSpec,
    PluginCommandGroup,
    register_command_group,
)
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.platform.message import IncomingMessage
from src.plugins.yawn_core.platform.telegram import (
    incoming_from_telegram,
    native_message_from_telegram,
    parse_telegram_command,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.plugins.yawn_core.telegram_private_access import (
    telegram_private_access_enabled,
)
from src.yawn_telegram_adapter import Adapter

from . import agent_bridge as bridge
from . import group_manage
from .telegram_group_capture import group_agent_admission
from .telegram_private_agent_identity import TelegramPrivateAgentIdentity
from .telegram_private_pilot_bootstrap import _settings
from .telegram_private_pilot_gate import authorize_telegram_private_pilot

_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT_GROUP_RELAY"
_POST = "转告到群"
_CONFIRM = "确认转告"
_CANCEL = "取消转告"
_NAMES = {
    _POST: "预览给此 Bot 所绑定的 Telegram 群的转告",
    _CONFIRM: "引用 Bot 的转告预览确认",
    _CANCEL: "引用 Bot 的转告预览取消",
}
_SOURCE = "telegram_private_relay"
_UNAVAILABLE = "无法验证你和 Bot 在绑定群的权限，未转告。"


def _enabled() -> bool:
    return (
        os.getenv(_FLAG) == "1"
        and bridge.enabled()
        and telegram_private_access_enabled()
    )


register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_core.yawn_agent.telegram_private_relay",
        display_name="Telegram 群转告",
        entrypoint=_POST,
        get_available_commands=lambda _: tuple(_NAMES) if _enabled() else (),
        commands=tuple(
            CommandSpec(
                name,
                explanation,
                scope="private",
                help_section="agent",
                platforms=frozenset({Platform.TELEGRAM}),
            )
            for name, explanation in _NAMES.items()
        ),
    )
)


@dataclass(frozen=True, slots=True)
class _Access:
    scope: bridge.RelayScope
    role: str
    display_name: str


def _request(bot: Bot, event: PrivateMessageEvent) -> tuple[str, str] | None:
    incoming = incoming_from_telegram(event)
    command = parse_telegram_command(incoming.text, bot.username) if incoming else None
    return (
        (command[0][1:], command[1]) if command and command[0][1:] in _NAMES else None
    )


def _matches(bot: Bot, event: PrivateMessageEvent) -> bool:
    # Reserve these commands even when disabled: don't pass private drafts to a model.
    return _request(bot, event) is not None


def _original(event: PrivateMessageEvent) -> bool:
    native = native_message_from_telegram(event)
    return not (
        event.forward_date is not None
        or event.forward_from is not None
        or event.forward_from_chat is not None
        or event.forward_sender_name
        or event.via_bot is not None
        or event.has_protected_content
        or (native is not None and native.forward_origin is not None)
    )


async def _identity(
    bot: Bot, event: PrivateMessageEvent
) -> TelegramPrivateAgentIdentity | None:
    if not _enabled() or not isinstance(bot.adapter, Adapter):
        return None
    try:
        async with get_session() as db:
            return await authorize_telegram_private_pilot(
                bot, event, db, settings=_settings(os.environ)
            )
    except SQLAlchemyError:
        return None


@dataclass(slots=True)
class _Relay:
    bot: Bot
    adapter: Adapter
    event: PrivateMessageEvent
    incoming: IncomingMessage
    actor: TelegramPrivateAgentIdentity

    async def access(self) -> _Access | None:
        chat = self.adapter.current_group_agent_target(self.bot)
        if chat is None or await _identity(self.bot, self.event) != self.actor:
            return None
        group = ChatIdentity(Platform.TELEGRAM, IdentityKind.GROUP, str(chat))
        # Reuse the existing group feature, roster, privacy and mapping checks.
        # Pass only identity for admission, never the private draft.
        bound = IncomingMessage(self.actor.user, group, self.incoming.message_id, "")
        try:
            async with get_session() as db:
                admitted = await group_agent_admission(
                    db, bound, bot_id=int(self.bot.self_id)
                )
            if admitted is None or admitted[0] != self.actor.storage_user_id:
                return None
            user_key, group_key, _, _ = admitted
            uid = self.event.from_.id
            bot_id = int(self.bot.self_id)
            member = await self.bot.get_chat_member(chat_id=chat, user_id=uid)
            bot_member = await self.bot.get_chat_member(chat_id=chat, user_id=bot_id)
            policy = group_manage.policy_for(group_key, strict=True)
            if not (
                member.user.id == uid
                and not member.user.is_bot
                and member.status in {"creator", "administrator"}
                and bot_member.user.id == bot_id
                and bot_member.user.is_bot
                and bot_member.status in {"creator", "administrator"}
                and policy["enabled"]
                and policy["private_enabled"]
                and policy["allow_relay"]
                and _enabled()
                and self.adapter.current_group_agent_target(self.bot) == chat
            ):
                return None
        except (
            OSError,
            SQLAlchemyError,
            TelegramAdapterException,
            ValueError,
            TypeError,
        ):
            # Unavailable, corrupted or incomplete permissions are not permission.
            return None
        name = " ".join(member.user.first_name.split())[:20]
        role = "owner" if member.status == "creator" else "admin"
        return _Access(
            bridge.RelayScope(
                self.bot.self_id, self.actor.user, user_key, group, group_key
            ),
            role,
            name,
        )

    async def reply(
        self, text: str, scope: bridge.RelayScope | None = None
    ) -> str | None:
        async def allowed() -> bool:
            if scope is None:
                return await _identity(self.bot, self.event) == self.actor
            access = await self.access()
            return access is not None and access.scope == scope

        try:
            return await self.adapter.send_guarded_private_text(
                self.bot,
                chat_id=self.event.chat.id,
                text=text,
                before_attempt=allowed,
                confidential=True,
            )
        except (
            TelegramAdapterException,
            TelegramOutboundAuthorizationError,
            TelegramRateLimitError,
            ValueError,
        ):
            return None

    async def propose(self, argument: str, access: _Access) -> None:
        scope = access.scope
        try:
            body = bridge.normalize_relay("post", argument)
            info = await self.bot.get_chat(chat_id=int(scope.group.platform_id))
        except bridge.BridgeError as exc:
            await self.reply(str(exc))
            return
        except (TelegramAdapterException, ValueError):
            await self.reply(_UNAVAILABLE)
            return
        if str(info.id) != scope.group.platform_id or info.type not in {
            "group",
            "supergroup",
        }:
            await self.reply(_UNAVAILABLE)
            return
        text = bridge.relay_text("post", access.display_name, body)
        label = info.title or "已绑定的群"
        preview = (
            f"发往 Telegram 群「{label}」（{info.id}）。"
            "以下是会公开发送的完整文字：\n\n"
            f"{text}\n\n请引用这条预览发送 /确认转告，或引用它发送 /取消转告。"
        )
        item, reused = bridge.create_pending(
            scope.user_id,
            group_id=scope.group_id,
            group_name=label,
            kind="post",
            text=text,
            summary=preview,
            scope=scope,
            request_message_id=self.event.message_id,
        )
        if reused:
            return
        receipt = await self.reply(preview, scope)
        if receipt is not None:
            bridge.note_relay_preview(item, int(receipt))

    async def confirm(self, action: str, argument: str, access: _Access) -> None:
        scope = access.scope
        quote = self.event.reply_to_message
        if (
            argument
            or not isinstance(quote, PrivateMessageEvent)
            or quote.chat.id != self.event.chat.id
            or quote.from_.id != int(self.bot.self_id)
            or not quote.from_.is_bot
        ):
            await self.reply("请在本私聊引用这个 Bot 的转告预览，并发送完整命令。")
            return
        try:
            item = bridge.take_pending(
                scope.user_id,
                None,
                scope=scope,
                reply_to=quote.message_id,
                message_id=self.event.message_id,
            )
        except bridge.BridgeError as exc:
            await self.reply(str(exc))
            return
        if action == _CANCEL:
            await self.reply("已取消，没有发到群里。")
            return
        await self.send(item, access)

    async def send(self, item: bridge.PendingRelay, access: _Access) -> None:
        scope = access.scope

        async def allowed() -> bool:
            current = await self.access()
            return current is not None and current.scope == scope

        def audit(result: str, detail: str | None = None) -> bool:
            # The audit stores operation metadata, not private content.
            return bool(
                group_manage.audit(
                    scope.group_id,
                    actor_id=scope.user_id,
                    actor_role=access.role,
                    source=_SOURCE,
                    action="bridge_post",
                    result=result,
                    detail=detail,
                )
            )

        try:
            bridge.reserve_scoped_relay(scope)
        except bridge.BridgeError as exc:
            await self.reply(str(exc))
            return
        if not audit("approved"):
            await self.reply("暂时无法记录转告审计，没有发到群里。")
            return
        try:
            receipt = await self.adapter.send_guarded_group_agent_text(
                self.bot,
                chat_id=int(scope.group.platform_id),
                text=item.text,
                before_attempt=allowed,
            )
        except TelegramOutboundAuthorizationError:
            audit("denied")
            await self.reply("你或 Bot 的授权已变更，没有发到群里。")
            return
        except (TelegramAdapterException, TelegramRateLimitError, ValueError):
            receipt = None
        if receipt is None:
            audit("unconfirmed")
            await self.reply(
                "Telegram 未返回可验证的发送结果。"
                "请先检查群里是否已收到；没有自动重发。"
            )
            return
        saved = audit("success", f"Telegram message_id={receipt}")
        await self.reply(
            "已发到预览中的群。" if saved else "已发到群里；审计回执未能保存。"
        )


_commands = on_message(rule=Rule(_matches), priority=3, block=True)


@_commands.handle()
async def handle_telegram_private_relay(bot: Bot, event: PrivateMessageEvent) -> None:
    command = _request(bot, event)
    incoming = incoming_from_telegram(event)
    adapter = bot.adapter
    if (
        command is None
        or incoming is None
        or not _original(event)
        or not isinstance(adapter, Adapter)
    ):
        return
    actor = await _identity(bot, event)
    if actor is None:
        return
    relay = _Relay(bot, adapter, event, incoming, actor)
    access = await relay.access()
    if access is None:
        await relay.reply(_UNAVAILABLE)
        return
    action, argument = command
    if action == _POST:
        await relay.propose(argument, access)
    else:
        await relay.confirm(action, argument, access)
