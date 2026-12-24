# ruff: noqa: TID252
"""Telegram identities and transport for the original QQ ask/reply rules."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.platform.identity import ChatIdentity, IdentityKind, Platform
from src.plugins.yawn_core.platform.message import IncomingMessage
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
    TelegramRateLimitError,
)
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.group import agent_bridge as bridge
from src.plugins.yawn_core.yawn_agent.group import group_manage
from src.yawn_telegram_adapter import Adapter

from ..group.capture import group_agent_admission
from .pilot_bootstrap import _settings

if TYPE_CHECKING:
    from nonebot.adapters.telegram import Bot

_delivery_tasks: dict[bridge.RelayScope, asyncio.Task[None]] = {}
_pending_delivery_wake: set[bridge.RelayScope] = set()


def record_ask(
    scope: bridge.RelayScope, group_name: str, question: str, message_id: int,
) -> None:
    def save(record: dict[str, Any]) -> None:
        asks = record["telegram_asks"]
        bridge.append_relay_record(
            {"relays": asks}, group_id=scope.group_id, group_name=group_name,
            kind="ask", text=question, message_id=message_id,
        )
        asks[-1].update(bot_id=scope.bot_id, actor_id=scope.user_id,
                        actor_native=scope.actor.platform_id, telegram_push=True)

    group_manage.update(scope.group_id, save)


def _scope_rows(
    record: dict[str, Any], scope: bridge.RelayScope,
) -> list[dict[str, Any]]:
    return [
        item for item in record["telegram_asks"]
        if item.get("bot_id") == scope.bot_id
        and item.get("actor_id") == scope.user_id
        and item.get("actor_native") == scope.actor.platform_id
        and item.get("telegram_push") is True
    ]


def _own_asks(group_id: int, bot_id: str, user_id: int) -> list[dict[str, Any]]:
    return [
        item for item in group_manage.load(group_id, strict=True)["telegram_asks"]
        if item.get("bot_id") == bot_id and item.get("actor_id") == user_id
    ][-5:][::-1]


def _open(item: dict[str, Any]) -> bool:
    return item.get("status") == "open" and str(item.get("until", "")) > bridge.fmt(
        now_beijing()
    )


def ask_progress(group_id: int, bot_id: str, user_id: int) -> list[dict[str, Any]]:
    return [
        {"question": item["text"], "when": item["created"],
         "replies": len(item["replies"]), "open": _open(item)}
        for item in _own_asks(group_id, bot_id, user_id)
    ]


def private_answers(scope: bridge.RelayScope) -> str:
    batches = [
        item for item in _own_asks(scope.group_id, scope.bot_id, scope.user_id)
        if item.get("actor_native") == scope.actor.platform_id and item.get("replies")
    ]
    if not batches:
        return "这个群暂时没有可查看的代问回复。"
    # This is a read, not asynchronous push. Limit each result to fit Telegram.
    batches = [{**item, "replies": item["replies"][-5:]} for item in batches[:2]]
    return bridge.format_replies(batches)[:2000]


async def capture_reply(  # noqa: PLR0911 - exact reply and live permissions
    bot: Bot, event: GroupMessageEvent, incoming: IncomingMessage,
    *, group_id: int, user_id: int,
) -> bool:
    from .relay import _enabled, _original

    quote = event.reply_to_message
    if (
        not _enabled() or not _original(event)
        or event.from_.is_bot or event.sender_chat is not None
        or not isinstance(adapter := bot.adapter, Adapter)
        or not adapter.allows_group_dialogue(bot, event.chat.id)
        or getattr(event, "edit_date", None) is not None
        or not isinstance(quote, GroupMessageEvent)
        or quote.chat.id != event.chat.id
        or quote.from_.id != int(bot.self_id) or not quote.from_.is_bot
    ):
        return False
    try:
        record = await asyncio.to_thread(group_manage.load, group_id, strict=True)
        policy = record["policy"]
        if not (
            policy["enabled"] and policy["private_enabled"] and policy["allow_relay"]
        ):
            return False
        target = next(
            (item for item in record["telegram_asks"]
             if item.get("bot_id") == bot.self_id
             and item.get("message_id") == quote.message_id and _open(item)),
            None,
        )
        if target is None or target.get("actor_id") == user_id:
            return False
        native = str(target["actor_native"])
        settings = _settings(os.environ)
        if not settings.active or not any(
            entry.bot_id == bot.self_id and entry.user_id == native
            and entry.storage_user_id == target["actor_id"]
            for entry in settings.enrollment or ()
        ):
            return False
        owner = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, native)
        bound = IncomingMessage(owner, incoming.chat, incoming.message_id, "")
        async with get_session() as db:
            admitted = await group_agent_admission(db, bound, bot_id=int(bot.self_id))
            if (
                admitted is None or admitted[:2] != (target["actor_id"], group_id)
                or not await telegram_private_allowed(db, int(bot.self_id), int(native))
            ):
                return False
        if not adapter.allows_group_dialogue(bot, event.chat.id):
            return False
        saved = await asyncio.to_thread(
            _save_reply, group_id, target, event, incoming.text, user_id,
        )
    except (OSError, SQLAlchemyError, ValueError, TypeError, KeyError):
        return False
    if saved and target.get("telegram_push") is True:
        scope = bridge.RelayScope(
            bot.self_id, owner, int(target["actor_id"]), incoming.chat, group_id
        )
        schedule_answers(bot, scope)
    return saved


def _save_reply(
    group_id: int, target: dict[str, Any], event: GroupMessageEvent,
    text: str, user_id: int,
) -> bool:
    def save(record: dict[str, Any]) -> bool:
        policy = record["policy"]
        if not (
            policy["enabled"] and policy["private_enabled"] and policy["allow_relay"]
        ):
            return False
        for item in record["telegram_asks"]:
            if (
                any(
                    item.get(key) != target.get(key)
                    for key in (
                        "id", "bot_id", "message_id", "actor_id", "actor_native",
                    )
                )
                or not _open(item)
            ):
                continue
            reply, _ = bridge.append_relay_reply(
                item, from_id=user_id, from_name=event.from_.first_name, text=text,
                message_id=event.message_id, now=now_beijing(),
            )
            return reply is not None
        return False

    return group_manage.update(group_id, save)

def schedule_answers(bot: Bot, scope: bridge.RelayScope) -> None:
    if not _settings(os.environ).outbound_enabled:
        return
    if scope in _delivery_tasks:
        _pending_delivery_wake.add(scope)
        return

    async def run() -> None:
        try:
            await asyncio.sleep(bridge.reply_batch_seconds())
            while True:
                _pending_delivery_wake.discard(scope)
                delivered = await deliver_answers(bot, scope)
                if not delivered and scope not in _pending_delivery_wake:
                    break
        finally:
            _pending_delivery_wake.discard(scope)
            _delivery_tasks.pop(scope, None)

    _delivery_tasks[scope] = asyncio.create_task(run())


async def _delivery_allowed(bot: Bot, scope: bridge.RelayScope) -> bool:
    from .relay import _enabled

    adapter = bot.adapter
    settings = _settings(os.environ)
    if (
        bot.self_id != scope.bot_id or not isinstance(adapter, Adapter)
        or not _enabled() or not settings.active or not settings.outbound_enabled
        or not adapter.allows_group_dialogue(bot, int(scope.group.platform_id))
        or not any(
            entry.bot_id == scope.bot_id and entry.user_id == scope.actor.platform_id
            and entry.storage_user_id == scope.user_id
            for entry in settings.enrollment or ()
        )
    ):
        return False
    try:
        async with get_session() as db:
            admitted = await group_agent_admission(
                db, IncomingMessage(scope.actor, scope.group, "0", ""),
                bot_id=int(scope.bot_id),
            )
            if (
                admitted is None or admitted[:2] != (scope.user_id, scope.group_id)
                or not await telegram_private_allowed(
                    db, int(scope.bot_id), int(scope.actor.platform_id)
                )
            ):
                return False
        policy = group_manage.policy_for(scope.group_id, strict=True)
        return bool(
            policy["enabled"] and policy["private_enabled"] and policy["allow_relay"]
        )
    except (OSError, SQLAlchemyError, ValueError, TypeError):
        return False


def _claim_answers(scope: bridge.RelayScope) -> list[dict[str, Any]]:
    def claim(record: dict[str, Any]) -> list[dict[str, Any]]:
        items = _scope_rows(record, scope)
        batches = bridge.reply_batches([
            {**item, "replies": [
                row for row in item["replies"] if not row.get("telegram_push_attempted")
            ]}
            for item in items
        ])
        # Bound one outgoing Telegram message. Claim only replies actually included.
        batches = [
            {**item, "replies": item["replies"][:2]} for item in batches[:2]
        ]
        for batch in batches:
            for item in items:
                if item["id"] == batch["id"]:
                    for row in item["replies"]:
                        if row in batch["replies"]:
                            row["telegram_push_attempted"] = True
            for row in batch["replies"]:
                row["telegram_push_attempted"] = True
        return batches

    return group_manage.update(scope.group_id, claim)


async def deliver_answers(bot: Bot, scope: bridge.RelayScope) -> bool:
    """Send one batch to the owner and acknowledge only a verified receipt."""
    adapter = bot.adapter
    if not isinstance(adapter, Adapter) or not await _delivery_allowed(bot, scope):
        return False

    async def current() -> bool:
        return await _delivery_allowed(bot, scope)

    try:
        batches = await asyncio.to_thread(_claim_answers, scope)
        if not batches:
            return False
        receipt = await adapter.send_guarded_private_text(
            bot, chat_id=int(scope.actor.platform_id),
            text=bridge.format_replies(batches),
            before_attempt=current, confidential=True,
        )
        if not receipt.isascii() or not receipt.isdecimal() or receipt.startswith("0"):
            return False

        def confirm(record: dict[str, Any]) -> None:
            bridge.confirm_reply_snapshot(_scope_rows(record, scope), batches)

        await asyncio.to_thread(group_manage.update, scope.group_id, confirm)
    except (
        OSError, ValueError, TypeError, KeyError, TelegramAdapterException,
        TelegramRateLimitError, TelegramOutboundAuthorizationError,
    ):
        # A send without a verified receipt is not retried blindly. The original
        # reply is still available on explicit private lookup.
        return False
    return True
