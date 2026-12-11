"""Human-confirmed private→group posts through the original Agent bridge."""

import os
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from nonebot import on_message
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import GroupMessageEvent, PrivateMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot.rule import Rule
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.command_catalog import (
    CommandSpec,
    PluginCommandGroup,
    register_command_group,
)
from src.plugins.yawn_core.platform.capabilities import MediaKind, platform_capabilities
from src.plugins.yawn_core.platform.command import CommandActor
from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.platform.message import (
    Attachment,
    AttachmentKind,
    IncomingMessage,
)
from src.plugins.yawn_core.platform.telegram import (
    incoming_from_telegram,
    incoming_with_attachments_from_telegram,
    native_message_from_telegram,
    parse_telegram_command,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.plugins.yawn_core.telegram_group import _GROUP_ROUTE_KEY
from src.plugins.yawn_core.telegram_private_access import (
    telegram_private_access_enabled,
    telegram_private_allowed,
)
from src.yawn_telegram_adapter import Adapter

from . import agent_bridge as bridge
from . import group_manage
from .telegram_group_capture import group_agent_admission
from .telegram_private_agent_identity import (
    TelegramPrivateAgentIdentity,
    resolve_telegram_private_command_actor,
)
from .telegram_private_pilot_bootstrap import _settings
from .telegram_private_pilot_gate import authorize_telegram_private_pilot

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .private_tools import PrivateToolContext, ScopedPrivateLeaf
    from .tool_execution import (
        NativeToolBinding,
        ToolExecutionContext,
        ToolHandlerResult,
    )

_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT_GROUP_RELAY"
_POST = "转告到群"
_DOCUMENT = "文件到群"
_RENAME = "代改群名"
_HANDOFF = "转到我的私聊"
_LINK = "共享群记忆"
_VIEW = "我的互通记忆"
_UNLINK = "撤销共享记忆"
_CONFIRM = "确认转告"
_CANCEL = "取消转告"
_NAMES = {
    _RENAME: "核对群名后代改此 Bot 绑定群的名称",
    _DOCUMENT: "引用自己在本私聊上传的文件，预览后发往绑定群",
    _HANDOFF: "将自己在本群指定的文字交给本 Bot 的本人私聊",
    _LINK: "指定一句可在绑定群共享的本人记忆",
    _VIEW: "查看本人明确授权互通的记忆",
    _UNLINK: "清除本人在当前绑定群的共享记忆",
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
                scope=(
                    "group"
                    if name == _HANDOFF
                    else "all"
                    if name in {_VIEW, _CONFIRM, _CANCEL}
                    else "private"
                ),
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


def _request(
    bot: Bot, event: PrivateMessageEvent | GroupMessageEvent
) -> tuple[str, str] | None:
    incoming = incoming_from_telegram(event)
    command = parse_telegram_command(incoming.text, bot.username) if incoming else None
    if not command:
        return None
    name = command[0][1:]
    names = (
        {_HANDOFF, _CONFIRM, _CANCEL, _VIEW}
        if isinstance(event, GroupMessageEvent)
        else set(_NAMES) - {_HANDOFF}
    )
    return (name, command[1]) if name in names else None


def _matches(bot: Bot, event: PrivateMessageEvent | GroupMessageEvent) -> bool:
    # Reserve these commands even when disabled: don't pass private drafts to a model.
    return _request(bot, event) is not None


def _original(event: PrivateMessageEvent | GroupMessageEvent) -> bool:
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
    bot: Bot, event: PrivateMessageEvent | GroupMessageEvent
) -> TelegramPrivateAgentIdentity | None:
    if not _enabled() or not isinstance(bot.adapter, Adapter):
        return None
    try:
        async with get_session() as db:
            if isinstance(event, GroupMessageEvent):
                incoming = incoming_from_telegram(event)
                sid = str(event.from_.id)
                settings = _settings(os.environ)
                if (
                    incoming is None
                    or not settings.active
                    or settings.enrollment is None
                    or (bot.self_id, sid) not in settings.allowed_bot_users
                    or not await telegram_private_allowed(
                        db, int(bot.self_id), int(sid)
                    )
                ):
                    return None
                # Own private chat only: no arbitrary addressee, no fabricated event.
                owner = await resolve_telegram_private_command_actor(
                    CommandActor(incoming.sender, incoming.sender), db
                )
                return (
                    owner
                    if owner and settings.permits_mapping(bot.self_id, sid, owner)
                    else None
                )
            return await authorize_telegram_private_pilot(
                bot, event, db, settings=_settings(os.environ)
            )
    except SQLAlchemyError:
        return None


@dataclass(slots=True)
class _Relay:
    bot: Bot
    adapter: Adapter
    event: PrivateMessageEvent | GroupMessageEvent
    incoming: IncomingMessage
    actor: TelegramPrivateAgentIdentity

    async def access(self) -> _Access | None:
        chat = self.adapter.current_group_agent_target(self.bot)
        if (
            (isinstance(self.event, GroupMessageEvent) and chat != self.event.chat.id)
            or chat is None
            or await _identity(self.bot, self.event) != self.actor
        ):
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
    ) -> int | str | None:
        async def allowed() -> bool:
            if scope is None:
                return await _identity(self.bot, self.event) == self.actor
            access = await self.access()
            return access is not None and access.scope == scope

        try:
            if isinstance(self.event, GroupMessageEvent):
                return await self.adapter.send_guarded_group_agent_text(
                    self.bot,
                    chat_id=self.event.chat.id,
                    text=text,
                    before_attempt=allowed,
                )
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

    def document(self) -> Attachment | None:
        quote = self.event.reply_to_message
        if (
            not isinstance(quote, PrivateMessageEvent)
            or quote.chat.id != self.event.chat.id
            or quote.from_.id != self.event.from_.id
            or quote.from_.is_bot
            or not _original(quote)
        ):
            return None
        source = incoming_with_attachments_from_telegram(quote)
        if source is None or source.forwarded or len(source.attachments) != 1:
            return None
        doc = source.attachments[0]
        if (
            doc.kind is not AttachmentKind.DOCUMENT
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", doc.file_id)
            or not doc.file_name
            or not doc.file_name.isprintable()
            or doc.size_bytes is None
            or not doc.size_bytes > 0
        ):
            return None
        return doc

    async def propose(self, action: str, argument: str, access: _Access) -> bool:  # noqa: C901, PLR0911, PLR0912
        scope = access.scope
        text = ""
        doc = None
        try:
            if action == _DOCUMENT:
                doc = self.document() if not argument else None
                if doc is None:
                    await self.reply(
                        "只接受你在本私聊上传、有大小信息、能转发的文档；不接受路径或网址。"
                    )
                    return False
                limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
                    MediaKind.DOCUMENT
                )
                if limit is None or doc.size_bytes is None or doc.size_bytes > limit:
                    await self.reply(
                        f"文件超限：单个群文档最多 {(limit or 0) // 1024**2} MiB。"
                    )
                    return False
                kind, detail = (
                    "document",
                    f"将向群公开发送文件「{doc.file_name}」（{doc.size_bytes} 字节）；"
                    "不转发私聊说明。",
                )
            elif action == _RENAME:
                from .telegram_private_group_manage import PrivateGroupRename

                port = PrivateGroupRename(self, scope)
                text = await port.prepare(argument)
                kind, detail = "rename", f"确认后将把这个群的群名改为「{text}」。"
            elif action == _LINK:
                from .telegram_bridge_memory import shareable_note

                text = shareable_note(argument) or ""
                if not text:
                    await self.reply(
                        "请指定一句可共享的非敏感本人事实；不共享聊天记录。"
                    )
                    return False
                kind, detail = (
                    "link",
                    f"仅授权这个群在你本人请求时公开下列记忆，直到你撤销：\n{text}",
                )
            elif action == _HANDOFF:
                text = bridge.normalize_relay("post", argument)
                kind, detail = (
                    "handoff",
                    f"本 Bot 只会将以下文字发给你自己的已启用私聊：\n{text}",
                )
            else:
                text = bridge.relay_text(
                    "post",
                    access.display_name,
                    bridge.normalize_relay("post", argument),
                )
                kind, detail = "post", f"以下是会公开发送的完整文字：\n\n{text}"
            info = await self.bot.get_chat(chat_id=int(scope.group.platform_id))
        except (bridge.BridgeError, group_manage.ManageError) as exc:
            await self.reply(str(exc))
            return False
        except (TelegramAdapterException, ValueError):
            await self.reply(_UNAVAILABLE)
            return False
        if str(info.id) != scope.group.platform_id or info.type not in {
            "group",
            "supergroup",
        }:
            await self.reply(_UNAVAILABLE)
            return False
        label = info.title or "已绑定的群"
        preview = (
            f"绑定 Telegram 群「{label}」（{info.id}）。{detail}\n\n"
            "请引用这条预览发送 /确认转告，或引用它发送 /取消转告。"
        )
        item, reused = bridge.create_pending(
            scope.user_id,
            group_id=scope.group_id,
            group_name=label,
            kind=kind,
            text=text,
            summary=preview,
            scope=scope,
            request_message_id=self.event.message_id,
            origin="group" if isinstance(self.event, GroupMessageEvent) else "private",
        )
        if reused:
            return bool(item.preview_message_id)
        if doc is not None:
            item.extra["document"] = doc
        receipt = await self.reply(preview, scope)
        if receipt is not None:
            bridge.note_relay_preview(item, int(receipt))
        return bool(item.preview_message_id)

    async def confirm(self, action: str, argument: str, access: _Access) -> None:
        scope = access.scope
        quote = self.event.reply_to_message
        if (
            argument
            or not isinstance(quote, type(self.event))
            or quote.chat.id != self.event.chat.id
            or quote.from_.id != int(self.bot.self_id)
            or not quote.from_.is_bot
        ):
            await self.reply("请在当前对话引用这个 Bot 的转告预览，并发送完整命令。")
            return
        try:
            item = bridge.take_pending(
                scope.user_id,
                None,
                scope=scope,
                reply_to=quote.message_id,
                message_id=self.event.message_id,
                origin="group"
                if isinstance(self.event, GroupMessageEvent)
                else "private",
            )
        except bridge.BridgeError as exc:
            await self.reply(str(exc))
            return
        if action == _CANCEL:
            await self.reply("已取消，没有发送或保存。")
            return
        await self.send(item, access)

    async def send(self, item: bridge.PendingRelay, access: _Access) -> None:  # noqa: C901, PLR0911, PLR0912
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
                    action=f"bridge_{item.kind}",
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
            if item.kind == "rename":
                from .telegram_private_group_manage import PrivateGroupRename

                try:
                    await PrivateGroupRename(self, scope).execute(item.text)
                except group_manage.ManageError as exc:
                    audit("denied")
                    await self.reply(str(exc))
                    return
                audit("success")
                await self.reply("已修改预览中的群名。")
                return
            if item.kind == "link":
                from .telegram_bridge_memory import write_shared_note

                if not await allowed() or not write_shared_note(scope, item.text):
                    audit("denied")
                    await self.reply("未保存该授权。")
                    return
                audit("success")
                await self.reply(
                    "已授权此群查看这一条记忆；私聊 /撤销共享记忆 可随时清除。"
                )
                return
            if item.kind == "handoff":
                receipt = await self.adapter.send_guarded_private_text(
                    self.bot,
                    chat_id=int(scope.actor.platform_id),
                    text=f"〔从「{item.group_name}」转到你本人的私聊〕{item.text}",
                    before_attempt=allowed,
                    confidential=True,
                )
            elif item.kind == "document":
                doc = item.extra.get("document")
                if not isinstance(doc, Attachment):
                    await self.reply("原文件不可用，未发送。")
                    return
                receipt = await self.adapter.send_guarded_group_agent_document(
                    self.bot,
                    chat_id=int(scope.group.platform_id),
                    file_id=doc.file_id,
                    before_attempt=allowed,
                )
            else:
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
                "请先检查目标对话是否已收到；没有自动重发。"
            )
            return
        saved = audit("success", f"Telegram message_id={receipt}")
        where = "你本人的私聊" if item.kind == "handoff" else "预览中的群"
        await self.reply(
            f"已发到{where}。" if saved else f"已发到{where}；审计回执未能保存。"
        )


async def _agent_port(
    bot: Bot, event: PrivateMessageEvent | GroupMessageEvent
) -> _Relay | None:
    adapter = bot.adapter
    incoming = incoming_from_telegram(event)
    if not isinstance(adapter, Adapter) or incoming is None or not _original(event):
        return None
    actor = await _identity(bot, event)
    return _Relay(bot, adapter, event, incoming, actor) if actor is not None else None


async def group_bridge_bindings(
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    allowed: "Callable[[], Awaitable[bool]]",
) -> dict[str, "NativeToolBinding"]:
    """Use QQ's move_to_private proposal, never move anyone else's group history."""
    if not _enabled() or not any(
        term in incoming.text for term in ("私聊", "私信", "小窗")
    ):
        return {}
    relay = await _agent_port(bot, event)
    if not relay:
        return {}
    from .tool_execution import NativeToolBinding, ToolHandlerResult

    async def permitted() -> bool:
        return await allowed() and await relay.access() is not None

    async def propose(
        args: dict[str, Any],
        context: "ToolExecutionContext",  # noqa: ARG001
    ) -> "ToolHandlerResult":
        access = await relay.access() if await allowed() else None
        body = args.get("topic")
        if (
            access is None
            or not isinstance(body, str)
            or not body.strip()
            or body not in incoming.text
        ):
            return ToolHandlerResult(
                {
                    "proposed": False,
                    "detail": "只能转到本人私聊且仅限本人本轮给出的文字。",
                }
            )
        ready = await relay.propose(_HANDOFF, body, access)
        return ToolHandlerResult(
            {
                "proposed": ready,
                "sent_to_private": False,
                "requires_user_confirmation": ready,
            }
        )

    return {
        "move_to_private": NativeToolBinding(
            available=permitted,
            execute=propose,
            propose_only=True,
            fields=frozenset({"topic"}),
        )
    }


async def private_group_recent_scope(
    bot: Bot, event: PrivateMessageEvent,
) -> "tuple[ScopedPrivateLeaf, Callable[[], Awaitable[bool]]] | None":
    """An existing relay binding plus a separate explicit digest opt-in."""
    from .telegram_private_group_recent import (
        GROUP_RECENT_FLAG,
        explicit_group_recent,
        group_recent_leaf,
    )

    if os.getenv(GROUP_RECENT_FLAG) != "1":
        return None
    incoming = incoming_from_telegram(event)
    if incoming is None or not explicit_group_recent(incoming.text):
        return None
    relay = await _agent_port(bot, event)
    access = await relay.access() if relay is not None else None
    if relay is None or access is None:
        return None
    target = access.scope

    async def current() -> bool:
        updated = await relay.access()
        return updated is not None and updated.scope == target

    return await group_recent_leaf(bot, target, get_session, current)


async def private_bridge_leaves(  # noqa: C901
    bot: Bot, event: PrivateMessageEvent
) -> tuple["ScopedPrivateLeaf", ...]:
    """Expose the original post tool only to an explicit in-turn request to relay."""
    if not _enabled():
        return ()
    from .private_tools import TOOLS_BY_NAME, ScopedPrivateLeaf

    relay = await _agent_port(bot, event)
    if not relay:
        return ()
    original = relay.incoming.text
    is_post = bool(re.search(r"转告|通知群|发到群|群里(?:转发|说|发)|告诉群", original))
    is_rename = bool(re.search(r"改(?:一?下|个)?群名|群名.{0,6}(?:改|换|设)", original))
    if not (is_post or is_rename):
        return ()
    access = await relay.access()
    if not access:
        return ()

    def leaf_for(
        name: str, action: str, command: str, description: str
    ) -> ScopedPrivateLeaf:
        leaf = TOOLS_BY_NAME[name]
        view = replace(
            leaf,
            description=description,
            properties={
                "action": {**leaf.properties["action"], "enum": [action]},
                "text": leaf.properties["text"],
            },
            required=("action", "text"),
        )

        async def run(
            args: dict[str, Any], ctx: "PrivateToolContext"
        ) -> dict[str, Any]:
            body = args.get("text")
            current = await relay.access()
            if (
                not current
                or ctx.user_id != current.scope.user_id
                or ctx.bot_id != int(bot.self_id)
                or args.get("action") != action
                or not isinstance(body, str)
                or not body.strip()
                or body not in original
            ):
                return {
                    "proposed": False,
                    "note": "只能预览本人本轮原话，且必须具备本群权限。",
                }
            ok = await relay.propose(command, body, current)
            return {
                "proposed": ok,
                "done": False,
                "sent_to_group": False,
                "needs_confirm": ok,
            }

        return ScopedPrivateLeaf(view, run)

    leaves = []
    if is_post:
        leaves.append(
            leaf_for(
                "group_bridge", "post", _POST, "只预览绑定群的转告；须本人引用确认。"
            )
        )
    if is_rename:
        from .telegram_private_group_manage import PrivateGroupRename

        try:
            await PrivateGroupRename(relay, access.scope).access()
        except (group_manage.ManageError, TelegramAdapterException, OSError):
            pass
        else:
            leaves.append(
                leaf_for(
                    "group_manage",
                    "rename",
                    _RENAME,
                    "只预览绑定群的新群名；须本人引用确认。",
                )
            )
    return tuple(leaves)


_commands = on_message(
    rule=Rule(_matches), priority=3, block=True, state={_GROUP_ROUTE_KEY: True}
)


@_commands.handle()
async def handle_telegram_private_relay(
    bot: Bot, event: PrivateMessageEvent | GroupMessageEvent
) -> None:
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
    action, argument = command
    if action == _UNLINK and isinstance(event, PrivateMessageEvent) and not argument:
        from .telegram_bridge_memory import revoke_for_owner

        removed = revoke_for_owner(int(bot.self_id), actor)
        await relay.reply(
            "已撤销共享；不会再向群提供该记忆。"
            if removed
            else "暂时无法更改共享记忆。"
        )
        return
    access = await relay.access()
    if access is None:
        await relay.reply(_UNAVAILABLE)
        return
    if action in {_POST, _HANDOFF, _DOCUMENT, _LINK, _RENAME}:
        await relay.propose(action, argument, access)
    elif action in {_VIEW, _UNLINK}:
        from .telegram_bridge_memory import read_shared_note

        if argument:
            await relay.reply("请单独发送完整命令。")
            return
        note = read_shared_note(access.scope)
        await relay.reply(
            f"你授权在本群共享的记忆：{note}"
            if note
            else "你没有授权在此群共享的记忆。",
            access.scope,
        )
    else:
        await relay.confirm(action, argument, access)
