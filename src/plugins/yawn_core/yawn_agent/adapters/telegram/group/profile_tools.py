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
from src.plugins.yawn_core.data_models.user_group import UserGroup
from src.plugins.yawn_core.platform.telegram import native_message_from_telegram
from src.plugins.yawn_core.yawn_agent.group.insights.relations import (
    RELATION_TYPE_CHOICES,
    normalize_relation_type,
)
from src.plugins.yawn_core.yawn_agent.memory.hygiene import sanitize_fact
from src.plugins.yawn_core.yawn_agent.memory.scope import (
    MEMORY_MEMBER_CHECK_LIMIT,
    TelegramMemoryReceiver,
    confirm_memory_members,
)
from src.plugins.yawn_core.yawn_agent.tools.execution import NativeToolBinding
from src.plugins.yawn_core.yawn_agent.tools.handlers import memory

from .capture import _allowed_member, _mapped_user

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        ToolExecutionContext,
        ToolHandlerResult,
    )

SWITCH = "TELEGRAM_GROUP_AGENT_PROFILE_TOOLS"
_PROFILE = "get_person_profile"
_LIST = "list_user_relations"
_RECORD = "record_user_relation"
_BOND = "get_my_relationship"
_NOTE_BOND = "note_our_bond"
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


_BOND_FIELDS = {
    "我对你的称呼": "member_calls_bot",
    "你对我的称呼": "bot_calls_member",
    "我们的梗": "inside_joke",
    "我的边界": "boundary",
    "我们的共同经历": "moment",
}
_BOND_REQUEST = re.compile(
    r"本群记住(" + "|".join(_BOND_FIELDS) + r")\s*[：:]\s*(.{1,100})"
)


def _own_memory_request(request: str) -> tuple[str, dict[str, str]] | None:
    if request == "本群删除我的全部画像":
        return _FORGET, {}
    for label, key in {**_FACT_FIELDS, "常聊话题": "recurring_topic"}.items():
        if request == f"本群删除我的全部{label}":
            return _FORGET, {"key": key}
    if request == "本群删除我和你的关系":
        return _FORGET, {"key": "bot_bond"}
    if (match := _BOND_REQUEST.fullmatch(request)) and (content := match[2].strip()):
        return _NOTE_BOND, {"kind": _BOND_FIELDS[match[1]], "content": content}
    return _own_fact(request)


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


_EDGE_NOTE = re.compile(r"[，,]备注[：:]\s*(.{1,200})$")


def _requested_pair(
    request: str, labels: set[str], args: dict[str, Any], actor: int, other: int
) -> tuple[int, int] | None:
    """工具只能指定本人和已核实的另一方。有方向关系按原话定序。"""
    kind, note = args["type"], args.get("note")
    suffix = _EDGE_NOTE.search(request)
    if suffix:
        if not note or suffix[1].strip() != note or sanitize_fact(note) != note:
            return None
        request = request[: suffix.start()].rstrip()
    elif note is not None:
        return None
    if kind not in RELATION_TYPE_CHOICES:
        return None
    for label in labels:
        target = re.escape(label)
        matched = re.fullmatch(
            rf"(?:请|帮我)?(?:记住|记下|记录)(?:关系[：:\s]*)?\s*"
            rf"(?:(我和\s*{target}\s*是)|{target}\s*是我的?)([^\s。！!，,]+)[。！!]?",
            request,
        )
        if not matched or normalize_relation_type(matched[2]) != kind:
            continue
        if kind == "师徒":
            if matched[1] or matched[2] not in {"师父", "师傅", "徒弟"}:
                continue
            return (actor, other) if matched[2] == "徒弟" else (other, actor)
        return actor, other
    return None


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
        key: (int(identifier), nickname)
        for key, identifier, nickname in (
            await db.execute(
                select(BotUser.user_id, BotUser.platform_id, UserGroup.group_nickname)
                .join(UserGroup, UserGroup.user_id == BotUser.user_id)
                .where(
                    BotUser.platform == "telegram",
                    BotUser.user_id.in_(present),
                    UserGroup.group_id == turn.receiver.group_id,
                    UserGroup.is_active.is_(True),
                )
            )
        ).all()
    }
    return [
        {
            **row,
            "subject_user_id": native[row["subject_user_id"]][0],
            "subject_name": native[row["subject_user_id"]][1],
            "object_user_id": native[row["object_user_id"]][0],
            "object_name": native[row["object_user_id"]][1],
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
        or (
            name == _RECORD
            and (args["subject_user_id"] != turn.actor or target == turn.actor)
        )
        or ctx.actor_user_id != turn.user_id
        or ctx.group_id != turn.receiver.group_id
        or not await turn.allowed()
    ):
        msg = "只接受当前发言人或本条群消息明确提及的成员"
        raise PermissionError(msg)
    if name in {_REMEMBER, _FORGET, _NOTE_BOND} and _own_memory_request(
        turn.request
    ) != (name, args):
        msg = "仅能按原文处理本人明确指定的本群记忆"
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
    if name == _RECORD:
        labels = {
            v
            for v in turn.addresses[target]
            if sum(v in names for names in turn.addresses.values()) == 1
        }
        pair = _requested_pair(turn.request, labels, args, turn.user_id, key)
        if pair is None:
            raise PermissionError(
                "请本人明确说出关系，如「记住我和对方是同学」或「记住对方是我的师父」"
            )
        values = {**args, "subject_user_id": pair[0], "object_user_id": pair[1]}
    elif name in {_REMEMBER, _FORGET, _NOTE_BOND}:
        values = args
    else:
        values = {**args, "user_id": key}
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
        suffix = _EDGE_NOTE.search(request_text)
        note = (
            {"note": {"type": "string", "enum": [suffix[1].strip()]}} if suffix else {}
        )
        ports[_RECORD] = NativeToolBinding(
            enabled,
            partial(_execute, turn, _RECORD),
            fields=frozenset({"subject_user_id", "object_user_id", "type", *note}),
            options={"type": tuple(sorted(RELATION_TYPE_CHOICES))},
            property_overrides={
                **note,
                "type": {
                    "type": "string",
                    "description": "主体填当前发言人。师徒方向按原话确定。",
                },
                "subject_user_id": subject,
                "object_user_id": {"type": "integer", "enum": others},
            },
        )
    request = request_text.strip()
    if (
        not incoming.forwarded
        and incoming.message_id == str(event.message_id)
        and incoming.text.rstrip().endswith(request)
        and (fact := _own_memory_request(request))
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
