"""最小纯文本出站的 OneBot V11 实现。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.onebot.v11 import MessageSegment

from .message import TextOutbound
from .qq import qq_outbound_call

if TYPE_CHECKING:
    from nonebot.adapters.onebot.v11 import Bot

    from .message import OutboundText


class QQTextOutbound(TextOutbound):
    """使用指定的 QQ Bot 发送，不向默认 Bot 或其他平台回退。"""

    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_text(self, message: OutboundText) -> str:
        call = qq_outbound_call(message)
        response = await self._bot.call_api(
            call.api,
            **{
                call.id_field: call.target_id,
                "message": MessageSegment.text(call.text),
            },
        )
        message_id = response.get("message_id") if isinstance(response, dict) else None
        if type(message_id) is not int:
            msg = "OneBot 未返回有效的消息 ID"
            raise ValueError(msg)
        return str(message_id)
