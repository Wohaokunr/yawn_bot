# ruff: noqa: TID252
"""Human-confirmed private→group posts through the original Agent bridge."""

import asyncio
import os
import re
from collections.abc import Awaitable, Callable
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
from src.plugins.yawn_core.yawn_agent.group import agent_bridge as bridge
from src.plugins.yawn_core.yawn_agent.group import group_manage
from src.yawn_telegram_adapter import Adapter

from ..group.capture import group_agent_admission
from .agent_identity import (
    TelegramPrivateAgentIdentity,
    resolve_telegram_private_command_actor,
)
from .pilot_bootstrap import _settings
from .pilot_gate import authorize_telegram_private_pilot

if TYPE_CHECKING:
    from src.plugins.yawn_core.yawn_agent.private.tools import (
        PrivateToolContext,
        ScopedPrivateLeaf,
    )
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolExecutionContext,
        ToolHandlerResult,
    )

_FLAG = "YAWN_TELEGRAM_PRIVATE_PILOT_GROUP_RELAY"
_POST = "转告到群"
_ASK = "代问到群"
_ANSWERS = "查看群代问回复"
_DOCUMENT = "文件到群"
_RENAME = "代改群名"
_ANNOUNCE = "代发群公告"
_LIST_NOTICES = "查看我的群公告"
_AUDIT = "查看我的群代办记录"
_WITHDRAW = "撤销我的群公告"
_WITHDRAW_TEXT = re.compile(
    r"(?:请|帮我)?(?:撤销|撤回|删除)我的绑定群公告[：: ]+(tg:[0-9]+:-[0-9]+:[0-9]+)"
)
_NOTICE_TEXT = re.compile(
    r"(?:请|帮我)?(?:在|向)?绑定群(?:发布|发)(?:群)?公告[：:] *(.+)", re.DOTALL
)
_HANDOFF = "转到我的私聊"
_COMPLETE_HANDOFF = "完成私聊代办"
_LINK = "共享群记忆"
_VIEW = "我的互通记忆"
_UNLINK = "撤销共享记忆"
_CONFIRM = "确认转告"
_CANCEL = "取消转告"
_NAMES = {
    _LIST_NOTICES: "仅查询本人通过此 Bot 私聊发到绑定群的公告回执",
    _AUDIT: "查本人经此 Bot 处理的指定群近十条代办记录，不含正文",
    _WITHDRAW: "指定本人公告回执，引用预览确认撤回",
    _ANNOUNCE: "预览完整公告，引用确认后由此 Bot 发布到绑定群",
    _RENAME: "核对群名后代改此 Bot 绑定群的名称",
    _DOCUMENT: "引用自己在本私聊上传的文件，预览后发往绑定群",
    _HANDOFF: "将自己在本群指定的文字交给本 Bot 的本人私聊",
    _COMPLETE_HANDOFF: "引用本人私聊收到的交接，将该事项标为办结",
    _LINK: "指定一句可在绑定群共享的本人记忆",
    _VIEW: "查看本人明确授权互通的记忆",
    _UNLINK: "清除本人在当前绑定群的共享记忆",
    _POST: "预览给此 Bot 所绑定的 Telegram 群的转告",
    _ASK: "本人确认后在指定群发出公开问题，收集明确引用的回复",
    _ANSWERS: "在私聊查看本人在指定群里的代问回复",
    _CONFIRM: "引用 Bot 的转告预览确认",
    _CANCEL: "引用 Bot 的转告预览取消",
}
_SOURCE = "telegram_private_relay"
_UNAVAILABLE = "无法验证你和 Bot 在绑定群的权限，未转告。"
_ROOM_ARGUMENT = re.compile(r"^群=(-[1-9][0-9]{0,15})(?:\s+|[：:]|$)")
_EXPLICIT_DESTINATION = frozenset(
    {
        _POST, _ASK, _ANSWERS, _DOCUMENT, _RENAME, _ANNOUNCE, _COMPLETE_HANDOFF,
        _LIST_NOTICES, _WITHDRAW, _AUDIT,
    }
)
_GROUP_ORGANIZER = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?记到我的(?P<kind>待办|笔记)\s*[:：]\s*(?P<content>.+)"
)

_GROUP_REMINDER_MAX_CONTENT = 120
_GROUP_REMINDER_MAX_MINUTES = 525600
_GROUP_REMINDER = re.compile(
    r"(?:请\s*)?(?:在\s*)?(?P<when>[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}"
    r"|[1-9][0-9]{0,5}\s*分钟后)\s*私聊提醒我\s*[:：]\s*(?P<content>.+)"
)

_FOLLOWUPS = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:查(?:一下)?\s*我的私聊代办(?:进度)?"
    r"|我在本群的私聊代办进度|私聊那件事办好了吗)[？?。]?"
)
_HANDOFF_DELIVERY = {
    "success": bridge.STATUS_LABELS["opened"],
    "denied": "授权变更，未发送",
    "unconfirmed": "未确认送达",
}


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
    target_chat: int | None = None

    async def select_destination(self, action: str, argument: str) -> str | None:
        if action not in _EXPLICIT_DESTINATION or not isinstance(
            self.event, PrivateMessageEvent
        ):
            return argument
        if chosen := _ROOM_ARGUMENT.match(argument):
            self.target_chat = int(chosen[1])
            return argument[chosen.end():].strip()
        if argument.startswith("群=") or self.adapter.current_group_agent_target(
            self.bot
        ) is None:
            await self.reply(
                "请用 群=负数群ID 指定交接来源，例如 /完成私聊代办 群=-123。"
                if action == _COMPLETE_HANDOFF
                else "请用 群=负数群ID 指定目标，例如 /转告到群 群=-123 明天带书。"
            )
            return None
        return argument

    async def access(self) -> _Access | None:
        chat = self.target_chat
        if isinstance(self.event, GroupMessageEvent):
            chat = self.event.chat.id
        elif chat is None:
            chat = self.adapter.current_group_agent_target(self.bot)
        if (
            chat is None
            or not self.adapter.allows_group_dialogue(self.bot, chat)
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
                and self.adapter.allows_group_dialogue(self.bot, chat)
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
        self, text: str, scope: bridge.RelayScope | None = None,
        *, still_authorized: Callable[[], Awaitable[bool]] | None = None,
    ) -> int | str | None:
        async def allowed() -> bool:
            if still_authorized is not None and not await still_authorized():
                return False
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

    async def propose(self, action: str, argument: str, access: _Access) -> bool:  # noqa: C901, PLR0911, PLR0912, PLR0915
        scope = access.scope
        text = ""
        doc = None
        question = None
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
            elif action == _WITHDRAW:
                from .group_manage import PrivateGroupAction

                kind = "delete_notice"
                text = await PrivateGroupAction(self, scope, kind).prepare(argument)
                detail = f"将撤回你本人通过此 Bot 私聊发布的公告（{text}），不可恢复。"
            elif action in {_RENAME, _ANNOUNCE}:
                from .group_manage import PrivateGroupAction

                kind = "announce" if action == _ANNOUNCE else "rename"
                text = await PrivateGroupAction(self, scope, kind).prepare(argument)
                detail = (
                    f"确认后将以此 Bot 名义公开发布以下公告（不置顶）：\n{text}"
                    if kind == "announce"
                    else f"确认后将把这个群的群名改为「{text}」。"
                )
            elif action == _LINK:
                from ..bridge_memory import shareable_note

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
                    "本 Bot 只会在你自己的已启用私聊接着处理这段话，"
                    f"不回传私聊内容：\n{text}",
                )
            else:
                kind = "ask" if action == _ASK else "post"
                raw = bridge.normalize_relay(kind, argument)
                question = raw if kind == "ask" else None
                text = bridge.relay_text(
                    kind, access.display_name, raw,
                    ask_suffix="（引用回复这条，回复会汇总给提问者本人）",
                )
                detail = f"以下是会公开发送的完整文字：\n\n{text}"
                if kind == "ask":
                    detail += "\n你也同意本 Bot 在你仍有权限时私聊汇总这些回复。"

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
        if question is not None:
            item.extra["question"] = question
        receipt = await self.reply(preview, scope)
        if receipt is not None:
            bridge.note_relay_preview(item, int(receipt))
        return bool(item.preview_message_id)

    async def confirm(self, action: str, argument: str) -> None:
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
        if isinstance(self.event, PrivateMessageEvent):
            preview = bridge.private_relay_preview_scope(
                bot_id=self.bot.self_id,
                actor=self.actor.user,
                user_id=self.actor.storage_user_id,
                reply_to=quote.message_id,
            )
            if preview is None:
                await self.reply("请引用本 Bot 给你发的转告预览，预览可能已失效。")
                return
            self.target_chat = int(preview.group.platform_id)
        access = await self.access()
        if access is None:
            await self.reply(_UNAVAILABLE)
            return
        scope = access.scope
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

    async def complete_handoff(self, argument: str, access: _Access) -> None:
        quote = self.event.reply_to_message
        if (
            argument or not isinstance(self.event, PrivateMessageEvent)
            or not isinstance(quote, PrivateMessageEvent)
            or quote.chat.id != self.event.chat.id
            or quote.from_.id != int(self.bot.self_id)
            or not quote.from_.is_bot
        ):
            await self.reply("请引用本 Bot 在此私聊发送的代办交接消息。")
            return
        try:
            await asyncio.to_thread(
                _complete_handoff_receipt, access.scope, quote.message_id
            )
        except (bridge.BridgeError, OSError) as exc:
            await self.reply(
                str(exc) if isinstance(exc, bridge.BridgeError)
                else "暂时无法保存办结状态。"
            )
            return
        await self.reply("已标记办结。原群可查到状态，不会收到私聊内容。")

    async def read_ask_answers(self, argument: str, access: _Access) -> None:
        from .asks import private_answers

        if argument:
            await self.reply("请只发送命令和可选的 群=负数群ID。")
            return
        try:
            text = await asyncio.to_thread(private_answers, access.scope)
        except (OSError, TypeError, ValueError, KeyError):
            text = "暂时无法读取代问回复。"
        await self.reply(text, access.scope)

    async def deliver_handoff(
        self, item: bridge.PendingRelay, scope: bridge.RelayScope,
        allowed: "Callable[[], Awaitable[bool]]",
    ) -> str:
        from src.plugins.yawn_core.private_chat_bridge import private_turn_lock
        from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
        from src.plugins.yawn_core.yawn_agent.private.proactive.turns import (
            opening_notice,
        )

        from .handoff_tools import (
            confirmed_handoff_tool,
            is_handoff_tool_request,
        )
        from .history import TelegramTextHistoryKey
        from .pilot_bootstrap import (
            _complete,
            installed_private_pilot,
        )
        from .text_turn import run_telegram_handoff_turn

        key = TelegramTextHistoryKey(int(scope.bot_id), self.actor)
        fallback = f"〔从「{item.group_name}」转到你本人的私聊〕{item.text}"
        notice = opening_notice("handoff", {
            "id": item.id, "group_name": item.group_name,
            "topic": item.text, "asked": item.text, "reason": "asked",
        }, user_id=None)

        async def current() -> bool:
            return _settings(os.environ).outbound_enabled and await allowed()

        async with private_turn_lock(key):
            reply = None
            if _settings(os.environ).outbound_enabled:
                tool = confirmed_handoff_tool(
                    key, item.text,
                    (int(scope.group.platform_id), item.request_message_id), current,
                )
                if tool is not None or not is_handoff_tool_request(item.text):
                    reply = await run_telegram_handoff_turn(
                        key, notice, now=now_beijing(), complete=_complete,
                        current=current, leaf=tool.leaf if tool else None,
                    )
                if tool is not None:
                    reply = (
                        reply or tool.write_receipt if tool.verified else None
                    )
            text = reply[:2000] if reply else fallback
            receipt = await self.adapter.send_guarded_private_text(
                self.bot, chat_id=int(scope.actor.platform_id), text=text,
                before_attempt=current if reply else allowed, confidential=True,
            )
            if reply and (pilot := installed_private_pilot()) and await current():
                pilot.record_handoff_delivery(key, notice, text)
            return receipt


    async def send(self, item: bridge.PendingRelay, access: _Access) -> None:  # noqa: C901, PLR0911, PLR0912, PLR0915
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
                    receiver_bot_id=scope.bot_id,
                    result=result,
                    target_id=int(scope.bot_id) if item.kind == "handoff" else None,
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
            if item.kind in {"rename", "announce", "delete_notice"}:
                from .group_manage import PrivateGroupAction

                try:
                    port = PrivateGroupAction(self, scope, item.kind)
                    done = await port.execute(item.text)
                except group_manage.ManageError as exc:
                    audit("denied")
                    await self.reply(str(exc))
                    return
                audit("success")
                await self.reply(done)
                return
            if item.kind == "link":
                from ..bridge_memory import write_shared_note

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
                receipt = await self.deliver_handoff(item, scope, allowed)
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
        if item.kind == "ask":
            from .asks import record_ask

            try:
                await asyncio.to_thread(
                    record_ask, scope, item.group_name, item.extra["question"],
                    int(receipt),
                )
            except (OSError, ValueError, TypeError, KeyError):
                await self.reply("问题已发，但没有登记收集回复；不会自动补发。")
                return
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


def _group_organizer_request(text: str) -> dict[str, Any] | None:
    if match := _GROUP_ORGANIZER.fullmatch(text):
        kind = "todo" if match["kind"] == "待办" else "note"
        content = match["content"].strip()
        limit = 120 if kind == "todo" else 300
        if 0 < len(content) <= limit and content.isprintable():
            return {"kind": kind, "content": content}
    if match := _GROUP_REMINDER.fullmatch(text):
        when, content = match["when"], match["content"].strip()
        if not (0 < len(content) <= _GROUP_REMINDER_MAX_CONTENT
                and content.isprintable()):
            return None
        if when.endswith("分钟后"):
            minutes = int(when.removesuffix("分钟后").strip())
            if minutes <= _GROUP_REMINDER_MAX_MINUTES:
                return {"kind": "reminder", "content": content, "in_minutes": minutes}
        else:
            return {"kind": "reminder", "content": content, "at": when}
    return None


async def _group_private_key(
    relay: _Relay, event: GroupMessageEvent, allowed: "Callable[[], Awaitable[bool]]"
) -> int | None:
    if (
        not await allowed()
        or await _identity(relay.bot, event) != relay.actor
        or not relay.adapter.allows_group_dialogue(relay.bot, event.chat.id)
    ):
        return None
    try:
        async with get_session() as db:
            admission = await group_agent_admission(
                db, relay.incoming, bot_id=int(relay.bot.self_id)
            )
        if admission is None or admission[0] != relay.actor.storage_user_id:
            return None
        group_id = admission[1]
        policy = group_manage.policy_for(group_id, strict=True)
        return group_id if policy["private_enabled"] else None
    except (group_manage.ManageError, OSError, SQLAlchemyError, TypeError, ValueError):
        return None


def _is_handoff_receipt(row: dict[str, Any], user_id: int, bot_id: str) -> bool:
    return (
        row.get("source") == _SOURCE
        and row.get("action") == "bridge_handoff"
        and row.get("actor_id") == str(user_id)
        and row.get("target_id") == bot_id
    )


def _own_relay_audit(scope: bridge.RelayScope) -> str:
    """Return only typed status from receipts attributable to this exact bot."""
    labels = {
        "bridge_post": "转告", "bridge_ask": "代问", "bridge_document": "文件",
        "bridge_handoff": "转入私聊", "bridge_link": "授权记忆",
        "bridge_announce": "发布公告", "bridge_delete_notice": "撤回公告",
        "bridge_rename": "修改群名",
    }
    states = {
        "approved": "已批准", "success": "已办理",
        "denied": "未获准", "unconfirmed": "回执未确认",
    }
    items = []
    for row in group_manage.audit_rows(
        scope.group_id, actor_id=scope.user_id, limit=group_manage.AUDIT_LIMIT,
    ):
        if (
            row.get("source") != _SOURCE
            or row.get("receiver_bot_id") != scope.bot_id
            or not isinstance(at := row.get("at"), str)
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8}", at)
            or not (label := labels.get(str(row.get("action"))))
            or not (state := states.get(str(row.get("result"))))
        ):
            continue
        items.append(f"{at} {label}：{state}")
        if len(items) >= 10:  # noqa: PLR2004 - QQ group_manage.audit window
            break
    heading = f"本人经此 Bot 办理的群 {scope.group.platform_id} 记录："
    return "\n".join([heading, *items]) if items else "没有可核实的本人群代办记录。"


def _complete_handoff_receipt(scope: bridge.RelayScope, message_id: int) -> None:
    """Mark an exact private delivery receipt, not its quoted text."""
    def complete(record: dict[str, Any]) -> None:
        matches = [
            row for row in record["audit"]
            if _is_handoff_receipt(row, scope.user_id, scope.bot_id)
            and row.get("result") == "success"
            and row.get("detail") == f"Telegram message_id={message_id}"
        ]
        if len(matches) != 1:
            raise bridge.BridgeError("未找到这条消息在指定群的代办送达记录。")
        matches[0]["handoff_status"] = "done"

    group_manage.update(scope.group_id, complete)


def _handoff_delivery_view(
    group_id: int, user_id: int, bot_id: str,
) -> list[dict[str, Any]]:
    rows = group_manage.audit_rows(
        group_id, actor_id=user_id, action="bridge_handoff",
    )
    # No topic, private body, receipt IDs or other member's activity in a group.
    return [
        {
            "when": row["at"],
            "status": (
                bridge.STATUS_LABELS["done"]
                if row.get("result") == "success"
                and row.get("handoff_status") == "done"
                else _HANDOFF_DELIVERY[row["result"]]
            ),
        }
        for row in rows
        if _is_handoff_receipt(row, user_id, bot_id)
        and row.get("result") in _HANDOFF_DELIVERY
    ][:5]


async def _group_followups_binding(
    relay: _Relay, event: GroupMessageEvent, allowed: "Callable[[], Awaitable[bool]]"
) -> "NativeToolBinding | None":
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolHandlerResult,
    )

    from ..group.business_tools import addressed_request
    from .asks import ask_progress

    request = addressed_request(
        relay.incoming.text, (f"@{relay.bot.username}", "小助手")
    )
    if (
        getattr(event, "edit_date", None) is not None
        or not _FOLLOWUPS.fullmatch(request)
    ):
        return None

    async def permitted() -> bool:
        return await _group_private_key(relay, event, allowed) is not None

    async def read(
        args: dict[str, Any], context: "ToolExecutionContext",
    ) -> "ToolHandlerResult":
        group_id = await _group_private_key(relay, event, allowed)
        if args or group_id != context.group_id or (
            context.actor_user_id != relay.actor.storage_user_id or group_id is None
        ):
            msg = "只可查本人经本群发起的私聊代办。"
            raise PermissionError(msg)
        items = await asyncio.to_thread(
            _handoff_delivery_view, group_id, relay.actor.storage_user_id,
            relay.bot.self_id,
        )
        asks = await asyncio.to_thread(
            ask_progress, group_id, relay.bot.self_id, relay.actor.storage_user_id
        )
        return ToolHandlerResult({
            "moved_to_private": items, "asked_here_for_him": asks,
            "note": "只显示本群交接状态及已公开的提问和回复数量，不展示回复原文。",
        })

    return NativeToolBinding(available=permitted, execute=read, fields=frozenset())


async def _group_organizer_binding(
    relay: _Relay, event: GroupMessageEvent, allowed: "Callable[[], Awaitable[bool]]"
) -> "NativeToolBinding | None":
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolHandlerResult,
    )

    from ..group.business_tools import addressed_request
    from .agenda import add_telegram_private_todo
    from .history import TelegramTextHistoryKey
    from .notes import run_scoped_notes
    from .pilot_bootstrap import (
        telegram_private_agenda_root,
        telegram_private_profile_root,
    )
    from .reminders import add_telegram_group_reminder, reminder_root

    addresses = (f"@{relay.bot.username}", "小助手")
    original = addressed_request(relay.incoming.text, addresses)
    expected = _group_organizer_request(original)
    if expected is None or getattr(event, "edit_date", None) is not None:
        return None
    kind = expected["kind"]
    root_for = {
        "todo": telegram_private_agenda_root,
        "note": telegram_private_profile_root,
        "reminder": reminder_root,
    }[kind]
    root = root_for(os.environ)
    if root is None:
        return None
    key = TelegramTextHistoryKey(int(relay.bot.self_id), relay.actor)

    async def permitted() -> bool:
        return (
            root_for(os.environ) == root
            and await _group_private_key(relay, event, allowed) is not None
        )

    async def save(
        args: dict[str, Any], execution: "ToolExecutionContext",
    ) -> "ToolHandlerResult":
        if (
            args != expected
            or execution.actor_user_id != relay.actor.storage_user_id
            or not await permitted()
        ):
            msg = "只能记下本人这条群消息原样指定的内容。"
            raise PermissionError(msg)
        payload = {name: value for name, value in expected.items() if name != "kind"}
        payload["action"] = "add"
        if kind == "todo":
            await asyncio.to_thread(
                add_telegram_private_todo, root, key, now_beijing(), payload,
                source_message_id=event.message_id, source_chat_id=event.chat.id,
            )
        elif kind == "note":
            await asyncio.to_thread(
                run_scoped_notes, root, key, payload, now_beijing(),
                event.message_id, source_chat_id=event.chat.id,
            )
        else:
            await asyncio.to_thread(
                add_telegram_group_reminder, root, key, payload, now_beijing(),
                (event.chat.id, event.message_id),
            )
        return ToolHandlerResult({
            "saved": kind, "note": "已记到本人私聊。不要在群里列出个人清单。",
        })

    return NativeToolBinding(
        available=permitted, execute=save, fields=frozenset(expected),
        property_overrides={
            name: {
                "type": "integer" if type(value) is int else "string",
                "enum": [value],
            }
            for name, value in expected.items()
        },
    )


async def group_bridge_bindings(
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    allowed: "Callable[[], Awaitable[bool]]",
) -> dict[str, "NativeToolBinding"]:
    """Use QQ's move_to_private proposal, never move anyone else's group history."""
    wants_handoff = any(term in incoming.text for term in ("私聊", "私信", "小窗"))
    if not _enabled() or not (wants_handoff or "记到我的" in incoming.text):
        return {}
    relay = await _agent_port(bot, event)
    if not relay:
        return {}
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        NativeToolBinding,
        ToolHandlerResult,
    )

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

    bindings = {}
    if followups := await _group_followups_binding(relay, event, allowed):
        bindings["my_private_followups"] = followups
    elif wants_handoff:
        bindings["move_to_private"] = NativeToolBinding(
            available=permitted,
            execute=propose,
            propose_only=True,
            fields=frozenset({"topic"}),
        )
    if organizer := await _group_organizer_binding(relay, event, allowed):
        bindings["add_to_my_assistant"] = organizer
    return bindings


async def private_group_recent_scope(
    bot: Bot, event: PrivateMessageEvent,
) -> "tuple[ScopedPrivateLeaf, Callable[[], Awaitable[bool]]] | None":
    """An existing relay binding plus a separate explicit digest opt-in."""
    from .group_recent import (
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


async def _private_link_leaves(
    relay: _Relay,
    event: PrivateMessageEvent,
    request: tuple[dict[str, Any], str],
) -> tuple["ScopedPrivateLeaf", ...]:
    from ..memory_link_tools import memory_link_leaf

    if getattr(event, "edit_date", None) is not None or relay.incoming.forwarded:
        return ()
    access = await relay.access()
    if access is None:
        return ()

    async def link_allowed() -> bool:
        active = await relay.access()
        return active is not None and active.scope == access.scope

    async def preview_link(text: str) -> bool:
        return await relay.propose(_LINK, text, access)

    leaf = memory_link_leaf(
        access.scope, request, allowed=link_allowed, preview=preview_link,
    )
    return (leaf,) if leaf is not None else ()


async def private_bridge_leaves(  # noqa: C901, PLR0911
    bot: Bot, event: PrivateMessageEvent
) -> tuple["ScopedPrivateLeaf", ...]:
    """Expose the original bridge tool only to an explicit in-turn request."""
    if not _enabled():
        return ()
    from src.plugins.yawn_core.yawn_agent.private.tools import (
        TOOLS_BY_NAME,
        ScopedPrivateLeaf,
    )

    relay = await _agent_port(bot, event)
    if not relay:
        return ()
    original = relay.incoming.text
    from ..memory_link_tools import requested_link

    if request := requested_link(original):
        return await _private_link_leaves(relay, event, request)

    is_post = bool(re.search(r"转告|通知群|发到群|群里(?:转发|说|发)|告诉群", original))
    is_rename = bool(re.search(r"改(?:一?下|个)?群名|群名.{0,6}(?:改|换|设)", original))
    is_ask = bool(re.search(r"代问|(?:在|到)?群里问", original))
    notice = _NOTICE_TEXT.fullmatch(original.strip())
    withdraw = _WITHDRAW_TEXT.fullmatch(original.strip())
    if not (is_post or is_rename or is_ask or notice or withdraw):
        return ()
    access = await relay.access()
    if not access:
        return ()

    def leaf_for(
        name: str, action: str, command: str, description: str
    ) -> ScopedPrivateLeaf:
        leaf = TOOLS_BY_NAME[name]
        field = {_ANNOUNCE: "content", _WITHDRAW: "notice_id"}.get(command, "text")
        view = replace(
            leaf,
            description=description,
            properties={
                "action": {**leaf.properties["action"], "enum": [action]},
                field: leaf.properties[field],
            },
            required=("action", field),
        )

        async def run(
            args: dict[str, Any], ctx: "PrivateToolContext"
        ) -> dict[str, Any]:
            body = args.get(field)
            current = await relay.access()
            if (
                not current
                or current.scope != access.scope
                or ctx.user_id != current.scope.user_id
                or ctx.bot_id != int(bot.self_id)
                or args.get("action") != action
                or not isinstance(body, str)
                or not body.strip()
                or body not in original
                or (notice and body != notice[1].strip())
                or (withdraw and body != withdraw[1])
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
    if notice or withdraw:
        from .group_manage import PrivateGroupAction

        try:
            action = "delete_notice" if withdraw else "announce"
            await PrivateGroupAction(relay, access.scope, action).access()
        except (group_manage.ManageError, TelegramAdapterException, OSError):
            return ()
        return (leaf_for(
            "group_manage", action, _WITHDRAW if withdraw else _ANNOUNCE,
            "仅预览撤回本人指定回执的绑定群公告；须本人引用确认。"
            if withdraw else "只预览本人的绑定群公告原文；须本人引用预览确认，不置顶。",
        ),)
    if is_ask:
        leaves.append(
            leaf_for("group_bridge", "ask", _ASK, "预览公开代问；须本人引用确认。")
        )
    elif is_post:
        leaves.append(
            leaf_for(
                "group_bridge", "post", _POST, "只预览绑定群的转告；须本人引用确认。"
            )
        )
    if is_rename:
        from .group_manage import PrivateGroupAction

        try:
            await PrivateGroupAction(relay, access.scope).access()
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
async def handle_telegram_private_relay(  # noqa: C901, PLR0911, PLR0912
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
        from ..bridge_memory import revoke_for_owner

        removed = revoke_for_owner(int(bot.self_id), actor)
        await relay.reply(
            "已撤销共享；不会再向群提供该记忆。"
            if removed
            else "暂时无法更改共享记忆。"
        )
        return
    if action in {_CONFIRM, _CANCEL}:
        await relay.confirm(action, argument)
        return
    argument = await relay.select_destination(action, argument)
    if argument is None:
        return
    access = await relay.access()
    if access is None:
        await relay.reply(_UNAVAILABLE)
        return
    if action == _COMPLETE_HANDOFF:
        await relay.complete_handoff(argument, access)
    elif action == _ANSWERS:
        await relay.read_ask_answers(argument, access)
    elif action == _AUDIT:
        from ..group.manage import _SWITCH

        async def audit_allowed() -> bool:
            return group_manage.enabled() and os.getenv(_SWITCH) == "1"

        if argument or not await audit_allowed():
            await relay.reply("请只指定获准的绑定群，且需开启群管。")
            return
        await relay.reply(
            _own_relay_audit(access.scope), access.scope,
            still_authorized=audit_allowed,
        )
    elif action == _LIST_NOTICES:
        from .group_manage import PrivateGroupAction

        if argument:
            await relay.reply("请只指定你已获准的绑定群。")
            return
        try:
            port = PrivateGroupAction(relay, access.scope, "announce")
            text = await port.own_notices()
        except (
            group_manage.ManageError, TelegramAdapterException, OSError, ValueError,
            SQLAlchemyError,
        ):
            await relay.reply(_UNAVAILABLE)
            return
        await relay.reply(text, access.scope, still_authorized=port.allowed)
    elif action in {
        _POST, _ASK, _HANDOFF, _DOCUMENT, _LINK, _RENAME, _ANNOUNCE, _WITHDRAW,
    }:
        await relay.propose(action, argument, access)
    elif action in {_VIEW, _UNLINK}:
        from ..bridge_memory import read_shared_note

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
