# ruff: noqa: TID252
"""Bind Telegram's verified group trigger and text transport to the group Agent."""

from __future__ import annotations

import os
import time
from contextlib import nullcontext, suppress
from dataclasses import replace
from typing import Any

from nonebot import logger, on_message
from nonebot.adapters.telegram import Bot  # noqa: TC002 - matcher dependency
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.yawn_core.platform.telegram import (
    incoming_from_telegram,
    incoming_with_attachments_from_telegram,
    native_message_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.plugins.yawn_core.telegram_group import _GROUP_ROUTE_KEY
from src.plugins.yawn_core.yawn_agent.context.models import (
    build_current_turn,
    now_beijing,
)
from src.plugins.yawn_core.yawn_agent.group.collector import is_pending_trigger_expired
from src.plugins.yawn_core.yawn_agent.group.dialogue_support import (
    contains_word,
    persist_bot_reply,
)
from src.plugins.yawn_core.yawn_agent.group.native_text import process_native_group_text
from src.plugins.yawn_core.yawn_agent.group.trigger import (
    EXPLICIT_WAKE_WORDS,
    decide_explicit_group_trigger,
)
from src.plugins.yawn_core.yawn_agent.memory.scope import TelegramMemoryReceiver
from src.plugins.yawn_core.yawn_agent.prompts.persona import persona_call_names
from src.plugins.yawn_core.yawn_agent.runtime.progress_notice import strip_rhythm_markup
from src.yawn_telegram_adapter import Adapter

from .business_tools import addressed_request
from .capabilities import TELEGRAM_TEXT, enabled_group_bindings
from .capture import group_agent_admission
from .context import telegram_group_text_context
from .file_catalog import file_query, is_catalog_request, named_document
from .member import current_group_member
from .messages import NativeGroupReply
from .proactive import (
    route_native_group_participation,
    start_native_short_conversation,
)
from .reader import (
    explicit_member_search,
    telegram_group_history_reader,
    telegram_group_memory_reader,
    telegram_group_reader,
)

_TEXT_LIMIT = 4000

telegram_group_dialogue = on_message(
    priority=8, block=False, state={_GROUP_ROUTE_KEY: True}
)


@telegram_group_dialogue.handle()
async def respond_to_native_group_text(  # noqa: C901, PLR0911, PLR0912, PLR0915 - explicit entrypoint
    bot: Bot, event: GroupMessageEvent
) -> None:
    adapter = bot.adapter
    native = native_message_from_telegram(event)
    if (
        not isinstance(adapter, Adapter)
        or not adapter.allows_group_dialogue(bot, event.chat.id)
        or event.has_protected_content
        or (native is not None and native.forward_origin is not None)
        or event.forward_from is not None
        or event.forward_sender_name
    ):
        return

    incoming = incoming_from_telegram(event)
    if incoming is None and os.getenv("TELEGRAM_GROUP_AGENT_SANDBOX") == "1":
        incoming = incoming_with_attachments_from_telegram(event)
        if incoming is None or incoming.forwarded or not incoming.attachments:
            return
    if (
        incoming is None
        or not 0 < len(incoming.text) <= _TEXT_LIMIT
        or incoming.text.lstrip().startswith("/")
    ):
        return

    bot_id = int(bot.self_id)
    queued_at = time.monotonic()
    async with get_session() as session:
        admission = await group_agent_admission(session, incoming, bot_id=bot_id)
        if admission is None:
            return

    user, group, canonical_bot, config = admission
    if event.reply_to_message is not None:
        from ..private.asks import capture_reply

        if await capture_reply(bot, event, incoming, group_id=group, user_id=user):
            return

    username = f"@{bot.username.casefold()}" if bot.username else ""
    mentioned = any(
        (
            segment.type == "mention"
            and username
            and str(segment.data.get("text", "")).casefold() == username
        )
        or (
            segment.type == "text_mention"
            and getattr(segment.data.get("user"), "id", None) == bot_id
        )
        for segment in event.original_message
    )
    text = " ".join(incoming.text.casefold().split())
    trigger = decide_explicit_group_trigger(
        mentioned=mentioned,
        replied=isinstance(reply := event.reply_to_message, GroupMessageEvent)
        and reply.from_.id == bot_id,
        wake_word=any(
            contains_word(text, name)
            for name in (*EXPLICIT_WAKE_WORDS, *persona_call_names(config))
        ),
        reply_enabled=bool(config.reply_trigger_enabled),
        wake_enabled=bool(config.explicit_wakeup_enabled),
    )
    request_text = addressed_request(
        incoming.text, (username, *EXPLICIT_WAKE_WORDS, *persona_call_names(config))
    )
    if incoming.attachments and (
        trigger.source is None or request_text not in {"文件入箱", "查看附件"}
    ):
        return
    file_read = file_query(request_text)
    catalog_turn = is_catalog_request(request_text)
    document_turn = named_document(request_text) is not None
    scoped_file_turn = catalog_turn or document_turn
    if not scoped_file_turn:
        await route_native_group_participation(
            bot, event, incoming, admission,
            explicit=trigger.respond or trigger.wake_word,
        )
    if trigger.source is None:
        return

    async def allowed() -> bool:
        if not adapter.allows_group_dialogue(bot, event.chat.id):
            return False
        async with get_session() as session:
            verified = await group_agent_admission(session, incoming, bot_id=bot_id)
        if verified is None or verified[:3] != admission[:3]:
            return False
        config_now = verified[3]
        return (
            trigger.source != "reply" or bool(config_now.reply_trigger_enabled)
        ) and (
            trigger.source != "wake_word" or bool(config_now.explicit_wakeup_enabled)
        )

    async def result_allowed() -> bool:
        if file_read is not None:
            port = bindings.get(file_read.tool)
            return port is not None and await port.available()
        return await allowed()

    async def structured_allowed() -> bool:
        return (
            await allowed()
            and await current_group_member(bot, event.chat.id, event.from_.id)
            is not None
            and await allowed()
        )

    mention_pending = False

    async def deliver(
        text: str, reply_message_id: int | None, *, structured: bool = True
    ) -> int | None:
        nonlocal mention_pending
        body = text if structured else strip_rhythm_markup(text).strip()[:_TEXT_LIMIT]
        if body:
            receipt = await adapter.send_guarded_group_agent_text(
                bot, chat_id=event.chat.id, text=body,
                before_attempt=structured_allowed if structured else result_allowed,
                verify_sent_text=structured, reply_message_id=reply_message_id,
                **(
                    {"mention_actor": event.from_}
                    if structured and mention_pending else {}
                ),
            )
            mention_pending = False
            if (
                receipt is not None
                and os.getenv("TELEGRAM_GROUP_AGENT_STICKERS") == "1"
            ):
                from .stickers import note_group_sticker_plain

                note_group_sticker_plain(bot_id, event.chat.id, group)
            if (
                receipt is not None
                and not scoped_file_turn
                and adapter.allows_group_context(bot, event.chat.id)
                and await allowed()
            ):
                try:
                    async with get_session() as session:
                        await persist_bot_reply(
                            session,
                            canonical_bot,
                            group,
                            receipt,
                            body,
                            config.raw_retention_days,
                        )
                        await session.commit()
                    start_native_short_conversation(
                        bot, event, group, canonical_bot, config
                    )
                except SQLAlchemyError:
                    logger.warning("Telegram 群聊 Agent 回复已发送，历史未保存。")

            return receipt
        return None

    reply_port = NativeGroupReply(
        group, user, event.message_id, request_text, structured_allowed, deliver,
    )
    from ..private.attachment_export import _original

    explicit_reply = (
        await reply_port.bind_native(bot, event)
        if _original(event) and not incoming.forwarded
        and not scoped_file_turn and not incoming.attachments
        and getattr(event, "edit_date", None) is None else None
    )

    mention_pending = reply_port.mention is not None
    if explicit_reply is None and reply_port.reserved:
        return

    async def send(text: str) -> None:
        if not reply_port.attempted:
            await deliver(text, None, structured=False)

    current = build_current_turn(
        message_id=event.message_id,
        user_id=user,
        name=event.from_.first_name,
        role="member",
        title=None,
        content=incoming.text,
        trigger=trigger.source,
        received_at=now_beijing(),
    )

    async def within_queue_window() -> bool:
        return not is_pending_trigger_expired(queued_at) and await result_allowed()

    async def load_context(model: str) -> dict[str, Any]:
        if not adapter.allows_group_context(bot, event.chat.id):
            return {"group": {"name": "Telegram"}}
        async with get_session() as session:
            context = await telegram_group_text_context(
                session, group, canonical_bot, current, model=model,
                bot=bot if not incoming.forwarded and _original(event) else None,
                native_chat_id=event.chat.id,
            )
        if not adapter.allows_group_context(bot, event.chat.id):
            return {"group": {"name": "Telegram"}}
        return context

    async def tools_allowed() -> bool:
        return os.getenv("TELEGRAM_GROUP_AGENT_READ_TOOLS") == "1" and await allowed()

    if explicit_reply is not None:
        bindings = {"send_message": explicit_reply}
    else:
        bindings = await enabled_group_bindings(
            request_text=request_text,
            bot=bot,
            event=event,
            incoming=incoming,
            group_id=group,
            user_id=user,
            bot_id=canonical_bot,
            allowed=allowed,
            session_factory=get_session,
        )
    # A personal catalog request never widens to group history or other tools.
    if scoped_file_turn and not bindings:
        text = (
            "用法：列出我在本群的文件：收件箱，或 搜索我在本群的文件：关键词。"
            if catalog_turn and file_read is None
            else "本轮未开放这项群工作区文件操作。"
        )
        with suppress(TelegramOutboundAuthorizationError, TelegramAdapterException):
            await adapter.send_guarded_group_agent_text(
                bot, chat_id=event.chat.id, text=text, before_attempt=allowed,
            )
        return
    isolated = scoped_file_turn or explicit_reply is not None
    basic_reads = not isolated and await tools_allowed()
    reader = (
        telegram_group_reader(
            bot,
            event.chat.id,
            group,
            tools_allowed,
            session_factory=get_session,
            admin_list_requested=not incoming.forwarded
            and request_text.strip(" 。？！?!")
            in {"管理员有谁", "谁是管理员", "群主是谁", "查看管理名单", "列出管理员"},
            member_query=(
                explicit_member_search(request_text) if not incoming.forwarded else None
            ),
            recent_messages=telegram_group_history_reader(
                get_session,
                group,
                canonical_bot,
                event.message_id,
                allowed=tools_allowed,
                context_allowed=lambda: adapter.allows_group_context(
                    bot, event.chat.id
                ),
            ),
            search_memory=telegram_group_memory_reader(
                bot,
                user,
                get_session,
                TelegramMemoryReceiver(group, canonical_bot, bot_id, event.chat.id),
                allowed=tools_allowed,
                memory_on=lambda: (
                    adapter.allows_group_context(bot, event.chat.id)
                    and adapter.allows_group_memory_compaction(bot, event.chat.id)
                ),
            ),
        )
        if basic_reads or bindings
        else None
    )
    if reader is not None:
        reader = replace(
            reader,
            allowed=allowed,
            read_grant=tools_allowed,
            basic_reads=basic_reads,
            actor_scope=(group, user),
            bindings=bindings,
            discover_bindings=not isolated,
        )
    try:
        await process_native_group_text(
            config,
            current,
            platform=TELEGRAM_TEXT,
            bot_id=canonical_bot,
            allowed=within_queue_window,
            send=send,
            group_reader=reader,
            tool_session=get_session if reader is not None else nullcontext,
            load_context=load_context
            if not isolated and adapter.allows_group_context(bot, event.chat.id)
            else None,
        )
    except TelegramOutboundAuthorizationError:
        return
    except TelegramAdapterException:
        logger.warning("Telegram 群聊 Agent 回复发送失败；未记录正文。")
