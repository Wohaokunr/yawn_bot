"""Bind the QQ profile and relationship tools to one verified Telegram conversation."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.model import User
from sqlalchemy import select

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.platform.telegram import native_message_from_telegram

from .group_memory_scope import (
    MEMORY_MEMBER_CHECK_LIMIT,
    TelegramMemoryReceiver,
    confirm_memory_members,
)
from .memory import RELATION_TYPE_CHOICES, normalize_relation_type
from .telegram_group_capture import _allowed_member, _mapped_user
from .tool_execution import NativeToolBinding
from .tool_handlers import memory

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .tool_execution import ToolExecutionContext, ToolHandlerResult

SWITCH = "TELEGRAM_GROUP_AGENT_PROFILE_TOOLS"
_PROFILE = "get_person_profile"
_LIST = "list_user_relations"
_RECORD = "record_user_relation"
_BOND = "get_my_relationship"
_REMEMBER = "remember_about_me"
_FORGET = "forget_about_me"
_FACT_FIELDS = {
    "昵称": "display_name",
    "称呼": "preferred_address",
    "爱好": "hobby",
    "喜好": "preference",
    "不喜欢": "dislike",
    "技能": "skill",
    "近况": "current_status",
}
_FACT_REQUEST = re.compile(
    r"本群(记住|删除)我的(" + "|".join(_FACT_FIELDS) + r")\s*[：:]\s*(.{1,100})"
)


def _own_fact(request: str) -> tuple[str, dict[str, str]] | None:
    match = _FACT_REQUEST.fullmatch(request)
    if match is None or not match[3].strip():
        return None
    remember = match[1] == "记住"
    return (
        _REMEMBER if remember else _FORGET,
        {
            "key": _FACT_FIELDS[match[2]],
            "content" if remember else "keyword": match[3].strip(),
        },
    )


def _addresses(event: GroupMessageEvent) -> dict[int, set[str]]:
    """A non-actor must be a native mention or the author being replied to."""
    addresses: dict[int, set[str]] = {event.from_.id: {"我"}}
    for seg in event.original_message:
        if (
            seg.type == "text_mention"
            and isinstance(user := seg.data.get("user"), User)
            and not user.is_bot
        ):
            addresses.setdefault(user.id, set()).add(str(seg.data["text"]))
    reply = event.reply_to_message
    if (
        isinstance(reply, GroupMessageEvent)
        and reply.chat.id == event.chat.id
        and reply.sender_chat is None
        and not reply.from_.is_bot
    ):
        addresses.setdefault(reply.from_.id, set()).update(("你", "他", "她", "对方"))
    return addresses


def _explicit_edge(request: str, labels: set[str], kind: str) -> bool:
    if kind not in RELATION_TYPE_CHOICES:
        return False
    for label in labels:
        target = re.escape(label)
        matched = re.fullmatch(
            rf"(?:请|帮我)?(?:记住|记下|记录)(?:关系[：:\s]*)?\s*"
            rf"(?:我和\s*{target}\s*是|{target}\s*是我的?)([^\s。！!，,]+)[。！!]?",
            request,
        )
        if matched and normalize_relation_type(matched[1]) == kind:
            return True
    return False


@dataclass(frozen=True)
class _Turn:
    bot: Bot
    receiver: TelegramMemoryReceiver
    user_id: int
    actor: int
    request: str
    addresses: dict[int, set[str]]
    allowed: Callable[[], Awaitable[bool]]


async def _edges(
    turn: _Turn, db: Any, rows: list[dict[str, Any]], subject: int
) -> list[dict[str, Any]]:
    # Never ask the platform for its roster; only check endpoints of this
    # subject's actual bounded results. Drop rows if either end left or opted out.
    keys = {turn.user_id, subject}
    candidates = []
    for row in rows:
        ends = {row["subject_user_id"], row["object_user_id"]}
        if len(keys | ends) <= MEMORY_MEMBER_CHECK_LIMIT:
            keys.update(ends)
            candidates.append(row)
    present = await confirm_memory_members(db, turn.bot, turn.receiver, keys)
    if not {turn.user_id, subject} <= present:
        msg = "只能读取当前群内仍授权的成员关系"
        raise PermissionError(msg)
    native = {
        key: int(identifier)
        for key, identifier in (
            await db.execute(
                select(BotUser.user_id, BotUser.platform_id).where(
                    BotUser.platform == "telegram", BotUser.user_id.in_(present)
                )
            )
        ).all()
    }
    return [
        {
            **row,
            "subject_user_id": native[row["subject_user_id"]],
            "object_user_id": native[row["object_user_id"]],
        }
        for row in candidates
        if row["subject_user_id"] in native and row["object_user_id"] in native
    ]


async def _execute(
    turn: _Turn, name: str, args: dict[str, Any], ctx: ToolExecutionContext
) -> ToolHandlerResult:
    target = args.get("object_user_id" if name == _RECORD else "user_id", turn.actor)
    if (
        target not in turn.addresses
        or (name == _BOND and target != turn.actor)
        or ctx.actor_user_id != turn.user_id
        or ctx.group_id != turn.receiver.group_id
        or not await turn.allowed()
    ):
        msg = "只接受当前发言人或本条群消息明确提及的成员"
        raise PermissionError(msg)
    if name in {_REMEMBER, _FORGET} and _own_fact(turn.request) != (name, args):
        msg = "仅能按原文处理本人明确指定的本群画像"
        raise PermissionError(msg)
    if name == _RECORD and (
        args["subject_user_id"] != turn.actor
        or target == turn.actor
        or not _explicit_edge(
            turn.request,
            {
                v
                for v in turn.addresses[target]
                if sum(v in labels for labels in turn.addresses.values()) == 1
            },
            args["type"],
        )
    ):
        msg = "请本人 @ 或回复关系另一方，并明确说「记住我和对方是同学」"
        raise PermissionError(msg)

    db, room = ctx.session, turn.receiver.group_id
    key = await _mapped_user(db, str(target))
    if (
        key is None
        or (target == turn.actor and key != turn.user_id)
        or not await _allowed_member(db, room, key)
        or (
            name != _LIST
            and await confirm_memory_members(
                db, turn.bot, turn.receiver, {turn.user_id, key}
            )
            != {turn.user_id, key}
        )
        or not await turn.allowed()
    ):
        msg = "成员不在当前群内，或未开放这项功能"
        raise PermissionError(msg)
    values = (
        {"subject_user_id": turn.user_id, "object_user_id": key, "type": args["type"]}
        if name == _RECORD
        else args
        if name in {_REMEMBER, _FORGET}
        else {**args, "user_id": key}
    )
    result = await memory.handle(name, values, ctx, receiver=turn.receiver)
    if name == _LIST:
        result = replace(result, result=await _edges(turn, db, result.result, key))
        if not await turn.allowed():
            msg = "当前群已关闭关系查询"
            raise PermissionError(msg)
    elif name == _BOND:
        result = replace(result, result={**result.result, "user_id": target})
    return result


def profile_bindings(  # noqa: PLR0913 - identity and grant already verified by ingress
    *,
    bot: Bot,
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    group_id: int,
    user_id: int,
    bot_id: int,
    allowed: Callable[[], Awaitable[bool]],
    request_text: str,
) -> dict[str, NativeToolBinding]:
    native = native_message_from_telegram(event)
    if (
        event.forward_date
        or event.forward_from
        or event.forward_sender_name
        or (native and native.forward_origin)
        or event.via_bot
        or event.has_protected_content
        or int(incoming.sender.platform_id) != event.from_.id
        or int(incoming.chat.platform_id) != event.chat.id
    ):
        return {}

    async def enabled() -> bool:
        return os.getenv(SWITCH) == "1" and await allowed()

    receiver = TelegramMemoryReceiver(group_id, bot_id, int(bot.self_id), event.chat.id)
    turn = _Turn(
        bot, receiver, user_id, event.from_.id, request_text, _addresses(event), enabled
    )
    subject = {"type": "integer", "enum": [turn.actor]}
    target = {"type": "integer", "enum": sorted(turn.addresses)}
    ports = {
        name: NativeToolBinding(
            enabled,
            partial(_execute, turn, name),
            property_overrides={"user_id": subject if name == _BOND else target},
        )
        for name in (_PROFILE, _LIST, _BOND)
    }
    if others := sorted(turn.addresses.keys() - {turn.actor}):
        ports[_RECORD] = NativeToolBinding(
            enabled,
            partial(_execute, turn, _RECORD),
            fields=frozenset({"subject_user_id", "object_user_id", "type"}),
            options={"type": tuple(sorted(RELATION_TYPE_CHOICES))},
            property_overrides={
                "subject_user_id": subject,
                "object_user_id": {"type": "integer", "enum": others},
            },
        )
    request = request_text.strip()
    if (
        not incoming.forwarded
        and incoming.message_id == str(event.message_id)
        and incoming.text.rstrip().endswith(request)
        and (fact := _own_fact(request))
    ):
        name, values = fact
        ports[name] = NativeToolBinding(
            enabled,
            partial(_execute, turn, name),
            fields=frozenset(values),
            property_overrides={
                field: {"type": "string", "enum": [value]}
                for field, value in values.items()
            },
        )
    return ports
