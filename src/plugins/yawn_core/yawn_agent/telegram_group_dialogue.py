"""Bind Telegram's verified group trigger and text transport to the group Agent."""

from __future__ import annotations

import time

from nonebot import logger, on_message
from nonebot.adapters.telegram import Bot  # noqa: TC002 - matcher dependency
from nonebot.adapters.telegram.event import GroupMessageEvent
from nonebot.adapters.telegram.exception import TelegramAdapterException
from nonebot_plugin_orm import get_session

from src.plugins.yawn_core.platform.telegram import (
    incoming_from_telegram,
    native_message_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)
from src.yawn_telegram_adapter import Adapter

from .collector import is_pending_trigger_expired
from .context import build_current_turn, now_beijing
from .dialogue_native_text import process_native_group_text
from .dialogue_support import contains_word
from .group_trigger import EXPLICIT_WAKE_WORDS, decide_explicit_group_trigger
from .persona import persona_call_names
from .progress_notice import strip_rhythm_markup
from .telegram_group_capture import group_agent_admission

_TEXT_LIMIT = 4000

telegram_group_dialogue = on_message(priority=8, block=False)


@telegram_group_dialogue.handle()
async def respond_to_native_group_text(  # noqa: C901 - explicit entrypoint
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
    if incoming is None or not 0 < len(incoming.text) <= _TEXT_LIMIT:
        return

    bot_id = int(bot.self_id)
    queued_at = time.monotonic()
    async with get_session() as session:
        admission = await group_agent_admission(session, incoming, bot_id=bot_id)
        if admission is None:
            return

    user, _group, canonical_bot, config = admission
    reply = event.reply_to_message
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
        replied=isinstance(reply, GroupMessageEvent) and reply.from_.id == bot_id,
        wake_word=any(
            contains_word(text, name)
            for name in (*EXPLICIT_WAKE_WORDS, *persona_call_names(config))
        ),
        reply_enabled=bool(config.reply_trigger_enabled),
        wake_enabled=bool(config.explicit_wakeup_enabled),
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

    async def send(text: str) -> None:
        body = strip_rhythm_markup(text).strip()[:_TEXT_LIMIT]
        if body:
            await adapter.send_guarded_group_agent_text(
                bot, chat_id=event.chat.id, text=body, before_attempt=allowed
            )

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
        return not is_pending_trigger_expired(queued_at) and await allowed()

    try:
        await process_native_group_text(
            config,
            current,
            bot_id=canonical_bot,
            allowed=within_queue_window,
            send=send,
        )
    except TelegramOutboundAuthorizationError:
        return
    except TelegramAdapterException:
        logger.warning("Telegram 群聊 Agent 回复发送失败；未记录正文。")
