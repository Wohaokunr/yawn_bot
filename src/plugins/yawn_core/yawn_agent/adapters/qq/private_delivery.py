"""QQ 私聊的投递回执。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.onebot.v11.exception import ActionFailed, ApiNotAvailable

from src.plugins.yawn_core.yawn_agent.runtime.log import dbg_exc

if TYPE_CHECKING:
    from src.plugins.yawn_core.yawn_agent.private.proactive.decision import SendStatus


async def send_qq(bot: Any, user_id: int, message: Message | str) -> SendStatus:
    """字符串只按文本发送。由私聊发送器构建好的图文分段保持原样。"""
    if isinstance(message, str):
        message = Message(MessageSegment.text(message))
    try:
        receipt = await bot.send_private_msg(user_id=user_id, message=message)
    except (ActionFailed, ApiNotAvailable):
        return "failed"
    except Exception:  # noqa: BLE001 - 可能已送达，不能视为明确失败
        dbg_exc(f"QQ 后台私聊未确认送达 用户 {user_id}")
        return "delivery_unknown"
    if isinstance(receipt, dict) and receipt.get("message_id"):
        return "sent"
    return "delivery_unknown"
