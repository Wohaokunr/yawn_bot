"""Telegram 私聊的显式纯文本对话。未进入模式时不接管普通消息。"""

import asyncio
import os
import time
from typing import TYPE_CHECKING

from nonebot import require
from nonebot.adapters.telegram import Bot
from nonebot.adapters.telegram.event import PrivateMessageEvent
from nonebot.matcher import Matcher
from nonebot.plugin import on_message
from nonebot.rule import Rule
from nonebot_plugin_orm import async_scoped_session

require("yawn_core")

from .yawn_core.ai_chat import process_plain_text_turn
from .yawn_core.command_catalog import (
    CommandSpec,
    PluginCommandGroup,
    register_command_group,
)
from .yawn_core.command_identity import command_storage_ids, require_command_actor
from .yawn_core.permission import check_feature_permission
from .yawn_core.platform.identity import ChatIdentity, Platform
from .yawn_core.platform.message import OutboundText
from .yawn_core.platform.telegram import TelegramTextOutbound, incoming_from_telegram
from .yawn_core.private_chat_bridge import user_turn_lock
from .yawn_core.telegram_private import (
    TELEGRAM_PRIVATE_PILOT_PRIORITY,
    TELEGRAM_PRIVATE_PILOT_ROUTE,
    _parse_private_command,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from .yawn_core.yawn_agent.adapters.telegram.private.text_pilot import (
        TelegramPrivateTextPilot,
    )

_TELEGRAM = frozenset({Platform.TELEGRAM})
_OPEN = "/对话"
_CLOSE = "/退出"
_SEND_INTERVAL = 1.0
register_command_group(
    PluginCommandGroup(
        plugin_id="telegram_ai_chat",
        display_name="Telegram 纯文本对话",
        entrypoint="对话",
        commands=(
            CommandSpec(
                "对话",
                "开启纯文本对话，或附文字单次提问",
                scope="private",
                feature="ai_chat",
                platforms=_TELEGRAM,
            ),
            CommandSpec(
                "退出",
                "退出对话模式",
                scope="private",
                platforms=_TELEGRAM,
                display_level="advanced",
            ),
        ),
    )
)

# 不使用 QQ 队列、自动接管或 Agent；仅显式开启的私聊占用一个键。
_active: set[tuple[str, ChatIdentity]] = set()


def _matches(bot: Bot, event: PrivateMessageEvent) -> bool:
    incoming = incoming_from_telegram(event)
    if incoming is None:
        return False
    if incoming.text.lstrip().startswith("/"):
        cmd = _parse_private_command(event, bot)
        return cmd is not None and cmd.name in {_OPEN, _CLOSE}
    return (bot.self_id, incoming.sender) in _active


async def try_private_text_pilot(
    bot: Bot,
    event: object,
    *,
    pilot: "TelegramPrivateTextPilot | None" = None,
    now: "datetime",
) -> tuple[str, ...] | None:
    """Explicit handoff seam shared by the optional pilot matcher.

    Legacy owns its commands and any active legacy conversation. A discarded
    pilot turn never starts a second model request or a legacy session.
    """
    if pilot is None or not isinstance(event, PrivateMessageEvent):
        return None
    return await pilot.handle(
        bot, event, now=now, reserved_for_legacy=lambda: _matches(bot, event)
    )


_dialog = on_message(rule=Rule(_matches), priority=3, block=True)


@_dialog.handle()
async def _handle(
    bot: Bot, event: PrivateMessageEvent, session: async_scoped_session
) -> None:
    incoming = incoming_from_telegram(event)
    if incoming is None:
        return
    cmd = _parse_private_command(event, bot)
    key = (bot.self_id, incoming.sender)
    outbound = TelegramTextOutbound(bot)

    async def send(text: str) -> None:
        await outbound.send_text(OutboundText(incoming.chat, text))

    if cmd is not None and cmd.name == _CLOSE:
        was_active = key in _active
        _active.discard(key)
        await send("已退出对话模式。" if was_active else "你当前不在对话模式中。")
        return

    uid, gid = await command_storage_ids(require_command_actor(event), session)
    if not await check_feature_permission(uid, gid, "ai_chat", session):
        _active.discard(key)
        await send("当前未开启 AI 对话功能，请联系机器人管理员。")
        return

    if cmd is not None and not cmd.argument:
        _active.add(key)
        await send("已进入纯文本对话模式，直接发消息即可聊天。发送 /退出 结束。")
        return
    if cmd is None and key not in _active:
        return
    lock = user_turn_lock(uid)
    if lock.locked():
        await send("上一条消息还在生成，请稍后再发。")
        return
    async with lock:
        # 核心流按完整段落/上限拆分，不逐 token 调用 Telegram API。
        # 节流后再发下一段；成功返回的文本才写助手历史。
        last_send = 0.0

        async def send_segment(text: str) -> None:
            nonlocal last_send
            wait = last_send + _SEND_INTERVAL - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            await send(text)
            last_send = time.monotonic()

        await process_plain_text_turn(
            session,
            uid,
            cmd.argument if cmd else incoming.text.strip(),
            send_segment,
            platform="Telegram",
        )


def register_private_text_pilot(
    pilot: "TelegramPrivateTextPilot", *, clock: "Callable[[], datetime]"
) -> type[Matcher]:
    """Register one explicitly composed pilot in an isolated runtime.

    Startup calls this only for explicitly configured enrollment. The caller
    supplies the scoped gate and owns matcher registration and teardown. Legacy
    commands and conversations stay on their original, higher-priority route.
    """

    def eligible(bot: Bot, event: PrivateMessageEvent) -> bool:
        return pilot.accepts_event(event) and not _matches(bot, event)

    matcher = on_message(
        rule=Rule(eligible),
        priority=TELEGRAM_PRIVATE_PILOT_PRIORITY,
        block=False,
        state={TELEGRAM_PRIVATE_PILOT_ROUTE: pilot.accepts_event},
    )

    @matcher.handle()
    async def dispatch(bot: Bot, event: PrivateMessageEvent, matcher: Matcher) -> None:
        if (
            await try_private_text_pilot(bot, event, pilot=pilot, now=clock())
            is not None
        ):
            matcher.stop_propagation()

    return matcher


if os.getenv("YAWN_TELEGRAM_PRIVATE_PILOT") == "1":
    from .yawn_core.yawn_agent.adapters.telegram.private.pilot_bootstrap import (
        install_configured_telegram_private_pilot,
    )

    install_configured_telegram_private_pilot(register_private_text_pilot)
