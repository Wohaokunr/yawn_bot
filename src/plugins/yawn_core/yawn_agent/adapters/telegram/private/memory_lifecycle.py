# ruff: noqa: TID252
"""Private, owner-initiated recall and confirmed forgetting. No transcript import.

Legacy ChatSession lacks a receiving Bot identity. Only explicitly re-submitted
original private messages have verifiable Telegram provenance. Command notes
stay on the local route and are never included in a model tool response.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import PrivateMessageEvent
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
from src.plugins.yawn_core.platform.telegram import incoming_from_telegram
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.memory import (
    filters as group_memory_filters,
)
from src.plugins.yawn_core.yawn_agent.memory import (
    link as memory_link,
)
from src.plugins.yawn_core.yawn_agent.memory import (
    self_service as memory_self,
)
from src.plugins.yawn_core.yawn_agent.memory.hygiene import contains_pii, reject_reason
from src.plugins.yawn_core.yawn_agent.memory.retrieval import query_terms
from src.plugins.yawn_core.yawn_agent.memory.scope import TelegramMemoryReceiver
from src.plugins.yawn_core.yawn_agent.private import memory as private_memory
from src.plugins.yawn_core.yawn_agent.private.context import SharedGroup, group_bonds
from src.plugins.yawn_core.yawn_agent.private.tools import (
    _clean_summary,
    chat_recall_projection,
)
from src.plugins.yawn_core.yawn_agent.schedule.hub import confirm_seconds
from src.plugins.yawn_core.yawn_agent.tools.registry import allowlist_covers

from ..group.capture import _allowed_member, _mapped_user
from .attachment_export import _original
from .profile import (
    load_telegram_private_note,
    private_note_content,
    write_telegram_private_note,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager
    from datetime import datetime
    from pathlib import Path

    from nonebot.adapters.telegram import Bot
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory

    from .history import (
        TelegramPrivateTextHistory,
        TelegramTextHistoryKey,
    )

_AUTHORIZE = "/授权记忆原文"
_CONFIRM = "/确认忘记"
_CANCEL = "/取消忘记"
_READ = "/查我的记忆"
_PREVIEW = "/预览忘记"
_COMMANDS = {_READ, _AUTHORIZE, _PREVIEW, _CONFIRM, _CANCEL}
_MAX_PREVIEWS = 128
_HELP = (
    "回复自己发的纯文字发送 /授权记忆原文，允许本 Bot 跨会话记忆和检索这一条。"
    "用 /查我的记忆 私聊 关键词 或 /预览忘记 私聊和绑定群 关键词。"
    "范围可选私聊、绑定群或私聊和绑定群；可明选 群=-123,-456。"
    "最多 5 群。关键词可写「全部」。用 /查我的记忆 绑定群 关系 查看本群允许的关系资料。"
)
_SEARCH = re.compile(
    r"(/查我的记忆|/预览忘记) (私聊和绑定群|私聊|绑定群)"
    r"(?: 群=(-[1-9][0-9]{0,18}(?:,-[1-9][0-9]{0,18}){0,4}))? (.{1,40})"
)
_DENIED = "未验证当前授权或记录有变，请重新查询或预览。"


def lifecycle_command(text: str) -> bool:
    return text.strip().partition(" ")[0] in _COMMANDS


def _excerpt_scope(key: TelegramTextHistoryKey) -> str:
    return f"tm{key.bot_id:014x}"


def _agent(key: TelegramTextHistoryKey) -> str:
    from src.plugins.yawn_core.yawn_agent.memory.account_binding import (
        personal_fact_scope,
    )

    return personal_fact_scope(key.bot_id)


async def recall_authorized(
    db: AsyncSession, key: TelegramTextHistoryKey, query: str, now: datetime
) -> dict[str, Any]:
    from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_PERMISSION, ToolError

    if not query or contains_pii(query) or reject_reason(query):
        raise ToolError("只接受本人明确指定的安全关键词。", code=ERROR_PERMISSION)
    user = key.actor.storage_user_id
    terms = [item for item in dict.fromkeys([query, *query_terms(query)]) if item]
    filters = await group_memory_filters.load_filters(
        db, group_memory_filters.PrivateReceiver(_agent(key)), {user}, now
    )
    state = filters.get(user, memory_link.LinkState())
    facts = await private_memory.person_facts(
        db, user, now=now, memory_scope=_agent(key)
    )
    remembered = [
        item
        for item in facts
        if any(term in item["content"] for term in terms)
        and not memory_link.suppressed(
            user, item["key"], item["content"], now=now, state=state
        )
    ]
    saved = await private_memory.list_facts(
        db, user, now=now, memory_scope=_excerpt_scope(key)
    )
    rows = [
        (row.id, "user", row.content, row.created_at)
        for row in sorted(saved, key=lambda r: r.id, reverse=True)
        if row.source_kind == "agent"
        and row.memory_key.startswith("quote:")
        and any(term in row.content for term in terms)
        and not memory_link.text_suppressed(user, row.content, now=now, state=state)
    ]
    chat = chat_recall_projection(rows, terms, set())
    return {
        "remembered": remembered,
        "in_private_chat": chat,
        "found": bool(remembered or chat),
    }


@dataclass(frozen=True, slots=True)
class _Request:
    scope: str
    targets: tuple[int, ...]
    term: str

    @property
    def keyword(self) -> str | None:
        return self.term if self.term != "全部" else None


@dataclass(frozen=True, slots=True)
class _Preview:
    request: _Request
    receivers: tuple[TelegramMemoryReceiver, ...]
    digest: bytes
    notice: str
    receipt: int
    expiry: float


@dataclass(slots=True)
class _Snapshot:
    entries: list[AgentMemory]
    legacy: str | None = None
    relationships: tuple[str, ...] = ()

    def signature(self) -> bytes:
        values = sorted(
            (
                r.id,
                r.subject_user_id,
                r.scope,
                r.memory_type,
                r.memory_key,
                r.content,
                r.source_kind,
                r.updated_at,
                r.expires_at,
                r.group_id,
            )
            for r in self.entries
        )
        return hashlib.sha256(
            repr((values, self.legacy, self.relationships)).encode()
        ).digest()

    def display(self, rooms: dict[int, int]) -> list[str]:
        rows = []
        for row in self.entries:
            kind = (
                f"绑定群 {rooms[row.group_id]}"
                if row.group_id is not None
                else "关联账号"
                if row.scope == private_memory.PRIVATE_SCOPE
                else "命令"
                if row.scope.startswith("tg")
                else "授权原文"
                if row.scope.startswith("tm")
                else "私聊"
            )
            label = private_memory.KEY_LABELS.get(row.memory_key, "记忆")
            text = _clean_summary(row.content) or "内容已隐藏"
            rows.append(f"{kind}·{label}：{text[:64]}")
        if self.legacy:
            rows.append(f"旧命令：{self.legacy[:64]}")
        rows.extend(self.relationships)
        return rows


async def _own_relationship(
    db: AsyncSession, receiver: TelegramMemoryReceiver, user: int, now: datetime
) -> str | None:
    """只在本人选定、额外允许跨场景读关系的群里读取本 Bot 和本人的来往。"""
    cfg = await db.get(GroupAgentConfig, receiver.group_id, populate_existing=True)
    if not cfg or not allowlist_covers(
        "get_my_relationship", set(cfg.tool_allowlist or ())
    ):
        return None
    group = SharedGroup(
        receiver.group_id, f"绑定群 {receiver.native_chat_id}", agent_readable=True
    )
    views = await group_bonds(db, user, receiver.bot_id, [group], now=now)
    if not views:
        return None
    view = views[0]
    details = [view["stage"]]
    for key, label in (
        ("label", "印象"),
        ("calls_you", "你叫我"),
        ("you_call", "我叫你"),
        ("tone", "相处方式"),
        ("inside_jokes", "共同的梗"),
        ("boundaries", "边界"),
    ):
        if value := view.get(key):
            text = "、".join(value) if isinstance(value, list) else value
            details.append(f"{label} {text}")
    return f"{group.name}·我们的关系（只读）：" + "，".join(details)


@dataclass(slots=True)
class MemoryTurn:
    bot: Bot
    event: PrivateMessageEvent
    key: TelegramTextHistoryKey
    root: Path
    history: TelegramPrivateTextHistory
    session: Callable[[], AbstractAsyncContextManager[AsyncSession]]
    authorized: Callable[[], Awaitable[bool]]
    current_actor: Callable[[AsyncSession], Awaitable[bool]]

    async def receivers(
        self, request: _Request, *, deleting: bool
    ) -> tuple[TelegramMemoryReceiver, ...]:
        """No discovery: all named rooms must be verified or none are used."""
        if request.scope == "私聊":
            return ()
        selections = []
        for target in (request.targets or (None,)):
            receiver = await self.receiver(target, deleting=deleting)
            if (
                receiver.native_bot_id != self.key.bot_id
                or (target is not None and receiver.native_chat_id != target)
                or any(prior.group_id == receiver.group_id for prior in selections)
            ):
                raise PermissionError
            selections.append(receiver)
        return tuple(selections)

    async def receiver(
        self, target_chat: int | None, *, deleting: bool
    ) -> TelegramMemoryReceiver:
        """Verify exactly one selected, linked room including live permissions."""
        from ..group.profile_tools import SWITCH
        from ..memory_link_tools import permits_group_digest
        from .group_recent import GROUP_RECENT_FLAG
        from .relay import _agent_port

        if (
            not memory_link.group_self_facts_enabled()
            or os.getenv(SWITCH) != "1"
            or os.getenv(GROUP_RECENT_FLAG) != "1"
        ):
            raise PermissionError
        relay = await _agent_port(self.bot, self.event)
        if not relay or relay.actor != self.key.actor:
            raise PermissionError
        relay.target_chat = target_chat
        access = await relay.access()
        if not access or not permits_group_digest(access.scope):
            raise PermissionError
        target, room = int(access.scope.group.platform_id), access.scope.group_id
        if not relay.adapter.allows_group_context(self.bot, target):
            raise PermissionError
        async with self.session() as db:
            cfg = await db.get(GroupAgentConfig, room)
            bot_id = await _mapped_user(db, self.bot.self_id)
            allowed = set(cfg.tool_allowlist or ()) if cfg else set()
            if (
                not bot_id
                or bot_id >= 0
                or not allowlist_covers("get_person_profile", allowed)
                or (deleting and not allowlist_covers("forget_about_me", allowed))
                or not await _allowed_member(db, room, self.key.actor.storage_user_id)
            ):
                raise PermissionError
        return TelegramMemoryReceiver(room, bot_id, self.key.bot_id, target)

    async def snapshot(
        self,
        db: AsyncSession,
        request: _Request,
        receivers: tuple[TelegramMemoryReceiver, ...],
        *,
        deleting: bool,
    ) -> _Snapshot:
        from .text_pilot import telegram_note_scope

        user = self.key.actor.storage_user_id
        private = _agent(self.key)
        rows: list[AgentMemory] = []
        legacy = None
        if request.scope != "绑定群":
            for scope in (
                private,
                telegram_note_scope(self.key.bot_id),
                _excerpt_scope(self.key),
            ):
                rows.extend(
                    (await db.scalars(private_memory._base_query(user, scope))).all()
                )
            _, linked = await private_memory.linked_fact_rows(
                db, user, private, now_beijing()
            )
            rows.extend(linked)
            legacy = load_telegram_private_note(self.root, self.key)
            if legacy and request.keyword and request.keyword not in legacy:
                legacy = None
        for receiver in receivers:
            group = await memory_self._subject_rows(
                db, receiver.group_id, user, receiver=receiver
            )
            rows.extend(group.values())
        now = now_beijing()
        states: dict[int | None, memory_link.LinkState] = {}
        sources: list[
            TelegramMemoryReceiver | group_memory_filters.PrivateReceiver
        ] = []
        if request.scope != "绑定群":
            sources.append(group_memory_filters.PrivateReceiver(private))
        sources.extend(receivers)
        for source in sources:
            filters = await group_memory_filters.load_filters(db, source, {user}, now)
            states[source.group_id] = filters.get(user, memory_link.LinkState())
        relationships: list[str] = []
        if not deleting:
            for receiver in receivers:
                line = await _own_relationship(db, receiver, user, now)
                if line and (not request.keyword or request.keyword in line):
                    relationships.append(line)
        return _Snapshot(
            [
                row
                for row in rows
                if row.source_kind in {"agent", "auto"}
                and (
                    row.memory_key in memory_self.SELF_FACT_KEYS
                    or (
                        row.scope.startswith("tg")
                        and row.memory_key == private_memory.EXPLICIT_NOTE_KEY
                    )
                    or (
                        row.scope.startswith("tm")
                        and row.memory_key.startswith("quote:")
                    )
                    or (
                        row.group_id is not None and row.memory_key == "recurring_topic"
                    )
                )
                and (not request.keyword or request.keyword in row.content)
                and (
                    deleting
                    or (
                        (not row.expires_at or row.expires_at >= now)
                        and not memory_link.suppressed(
                            user,
                            row.memory_key,
                            row.content,
                            now=now,
                            scope="private" if row.group_id is None else "group",
                            group_id=row.group_id,
                            state=states[row.group_id],
                        )
                    )
                )
            ],
            legacy,
            tuple(relationships),
        )

    async def clear(
        self,
        db: AsyncSession,
        snapshot: _Snapshot,
        request: _Request,
        receivers: tuple[TelegramMemoryReceiver, ...],
    ) -> None:
        user = self.key.actor.storage_user_id
        now = now_beijing()
        by_room = {receiver.group_id: receiver for receiver in receivers}
        expected = {item.id for item in snapshot.entries}
        private = _agent(self.key)
        for scope, category, room in {
            (
                private
                if item.subject_user_id != user and item.group_id is None
                else item.scope,
                item.memory_key,
                item.group_id,
            )
            for item in snapshot.entries
        }:
            if room is None:
                remove = (
                    private_memory.forget_person
                    if scope == private
                    else private_memory.forget
                )
                outcome = await remove(
                    db,
                    user,
                    key=category,
                    keyword=request.keyword,
                    now=now,
                    memory_scope=scope,
                    expected_ids=expected,
                )
            elif receiver := by_room.get(room):
                outcome = await memory_self.forget_member_facts(
                    db,
                    room,
                    user,
                    raw_key=category,
                    keyword=request.keyword,
                    receiver=receiver,
                    expected_ids=expected,
                )
                await group_memory_filters.update_filter(
                    db, receiver, user, now=now, key=category, keyword=request.keyword
                )
            else:
                raise PermissionError
            if not outcome["changed"]:
                raise PermissionError
        # Quoted originals and operator notes are not typed facts. A later
        # extraction can assign any category, so suppress the requested term.
        if request.keyword and (
            snapshot.legacy
            or any(
                row.group_id is None and row.scope.startswith(("tg", "tm"))
                for row in snapshot.entries
            )
        ):
            await group_memory_filters.update_filter(
                db,
                group_memory_filters.PrivateReceiver(_agent(self.key)),
                user,
                now=now,
                key=None,
                keyword=request.keyword,
            )
        if not await self.current_actor(db):
            raise PermissionError
        if snapshot.legacy:
            if load_telegram_private_note(self.root, self.key) != snapshot.legacy:
                raise PermissionError
            if not write_telegram_private_note(self.root, self.key, None):
                raise PermissionError
        await db.commit()
        self.history.clear(self.key)

    async def authorize_quote(self) -> str:
        source = self.event.reply_to_message
        if (
            not isinstance(source, PrivateMessageEvent)
            or not 0 < source.message_id < self.event.message_id
            or not _original(source)
            or getattr(source, "edit_date", None) is not None
            or (incoming := incoming_from_telegram(source)) is None
            or incoming.sender != self.key.actor.user
            or incoming.chat != self.key.actor.user
            or incoming.forwarded
            or incoming.text.lstrip().startswith("/")
            or not (content := private_note_content(incoming.text))
        ):
            return "请直接回复你本人在这个私聊发的原始纯文字，单条不超过 240 字。"
        user = self.key.actor.storage_user_id
        scope = _excerpt_scope(self.key)
        identifier = f"quote:{source.message_id}"
        async with self.session() as db:
            if not await self.current_actor(db):
                raise PermissionError
            rows = (await db.scalars(private_memory._base_query(user, scope))).all()
            if any(row.memory_key == identifier for row in rows):
                return "这条原文已授权过，不重复保存。"
            if len(rows) >= private_memory.CONSOLIDATE_WINDOW:
                return "授权原文已达上限，请先预览并删除不再需要的原文。"
            await private_memory.remember(
                db, user, identifier, content, now=now_beijing(), memory_scope=scope
            )
            if not await self.current_actor(db):
                raise PermissionError
            await db.commit()
        return (
            "仅此条原文已授权本 Bot 在你的私聊检索，按原私聊记忆期限保存，不共享到群。"
        )


_Reply = tuple[str, ...] | None


class MemoryActions:
    """Single-use, expiring intents; bind to the actual Telegram send receipt."""

    def __init__(self) -> None:
        self.pending: dict[TelegramTextHistoryKey, _Preview] = {}

    def clear(self, bot: int, sender: object) -> None:
        for key, plan in tuple(self.pending.items()):
            if (
                key.bot_id == bot and key.actor.user == sender
            ) or plan.expiry <= monotonic():
                self.pending.pop(key, None)

    @staticmethod
    def quoted(turn: MemoryTurn, plan: _Preview) -> bool:
        event = turn.event
        quote = event.reply_to_message
        return (
            isinstance(quote, PrivateMessageEvent)
            and _original(quote)
            and not getattr(quote, "edit_date", None)
            and quote.from_.is_bot
            and quote.from_.id == turn.key.bot_id
            and quote.chat.id == event.chat.id
            and quote.message_id == plan.receipt < event.message_id
            and quote.original_message.extract_plain_text() == plan.notice
            and monotonic() < plan.expiry
        )

    async def handle(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self,
        turn: MemoryTurn,
        text: str,
        send: Callable[[str, Callable[[], Awaitable[bool]]], Awaitable[_Reply]],
    ) -> _Reply:
        key = turn.key
        event = turn.event
        if (
            not _original(event)
            or getattr(event, "edit_date", None) is not None
            or event.message_id <= 0
            or str(key.bot_id) != turn.bot.self_id
            or event.from_.is_bot
            or event.from_.id != event.chat.id
            or str(event.chat.id) != key.actor.user.platform_id
            or not await turn.authorized()
        ):
            return None
        try:
            if text == _AUTHORIZE:
                return await send(await turn.authorize_quote(), turn.authorized)
            if text == _CANCEL:
                self.pending.pop(key, None)
                return await send("已取消本人的记忆删除预览。", turn.authorized)
            plan = None
            if text == _CONFIRM:
                plan = self.pending.get(key)
                if plan is None or not self.quoted(turn, plan):
                    return await send(
                        "请回复本 Bot 尚未过期的原预览，未删除。", turn.authorized
                    )
                self.pending.pop(key, None)
                request = plan.request
                deleting = True
            elif match := _SEARCH.fullmatch(text):
                request = _Request(
                    match[2],
                    tuple(map(int, match[3].split(","))) if match[3] else (),
                    match[4].strip(),
                )
                if (
                    (request.scope == "私聊" and request.targets)
                    or request.term.startswith("群=")
                    or len(set(request.targets)) != len(request.targets)
                    or not request.term
                    or contains_pii(request.term)
                    or reject_reason(request.term)
                ):
                    return await send(_HELP, turn.authorized)
                deleting = match[1] == _PREVIEW
                if deleting:
                    self.pending.pop(key, None)
            else:
                return await send(_HELP, turn.authorized)
            if deleting and not memory_link.enabled():
                raise PermissionError
            receivers = await turn.receivers(request, deleting=deleting)
            if plan and receivers != plan.receivers:
                raise PermissionError

            async def valid() -> bool:
                try:
                    if (
                        not await turn.authorized()
                        or await turn.receivers(request, deleting=deleting) != receivers
                        or (deleting and not memory_link.enabled())
                    ):
                        return False
                    # 确认删除已在同一事务核对预览。查询/预览还得防止生成后解绑、
                    # 关系重置或群撤销许可后仍投递旧内容。
                    if plan:
                        return True
                    async with turn.session() as fresh:
                        if not await turn.current_actor(fresh):
                            return False
                        latest = await turn.snapshot(
                            fresh, request, receivers, deleting=deleting
                        )
                        return latest.signature() == signature
                except (PermissionError, SQLAlchemyError, ValueError):
                    return False

            async with turn.session() as db:
                if not await turn.current_actor(db):
                    raise PermissionError
                snapshot = await turn.snapshot(
                    db, request, receivers, deleting=deleting
                )
                signature = snapshot.signature()
                rows = snapshot.display({
                    r.group_id: r.native_chat_id for r in receivers
                })
                if plan:
                    if (
                        signature != plan.digest
                        or not await valid()
                        or not self.quoted(turn, plan)
                    ):
                        raise PermissionError
                    await turn.clear(db, snapshot, request, receivers)
            if plan:
                return await send(
                    f"已处理 {len(rows)} 条本人记忆。"
                    "只删除所选内容，不删除 Telegram 原消息或管理员资料。",
                    turn.authorized,
                )
            if not rows:
                return await send("所选范围未找到符合条件的本人记忆。", valid)
            selected = request.scope + (
                " " + ",".join(str(r.native_chat_id) for r in receivers)
                if receivers else ""
            )
            summary = "\n".join(rows)
            # Never split, truncate, or invite confirmation of a partial preview.
            if len(summary.encode("utf-16-le")) > 7000:  # noqa: PLR2004
                return await send(
                    "匹配项过多，请缩小群范围或指定更具体的关键词。", valid
                )
            if not deleting:
                return await send(f"{selected}：\n{summary}", valid)
            notice = (
                f"删除预览（{selected}）：{request.term}，涉及 {len(rows)} 条。\n"
                f"{summary}\n列表只移除匹配项；原消息和管理员资料不变。"
                f"请在 {confirm_seconds()} 秒内回复本条发送 {_CONFIRM}，"
                f"或发送 {_CANCEL}。"
            )
            receipt = await send(notice, valid)
            if (
                receipt
                and receipt[0].isascii()
                and receipt[0].isdecimal()
                and int(receipt[0]) > 0
            ):
                if len(self.pending) >= _MAX_PREVIEWS:
                    self.pending.pop(next(iter(self.pending)))
                self.pending[key] = _Preview(
                    request,
                    receivers,
                    signature,
                    notice,
                    int(receipt[0]),
                    monotonic() + confirm_seconds(),
                )
        except (SQLAlchemyError, OSError, ValueError, RuntimeError):
            return await send(_DENIED, turn.authorized)
        else:
            return receipt
