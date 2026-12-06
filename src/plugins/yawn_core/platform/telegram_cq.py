"""Project explicitly supplied OneBot v11 reply segments to Telegram plain text."""

from __future__ import annotations

from nonebot.adapters.onebot.v11 import Message, MessageSegment

_MAX_CQ_SOURCE_CHARS = 65_536
_PLACEHOLDERS = {
    "face": "[表情]",
    "image": "[图片]",
    "record": "[语音]",
    "video": "[视频]",
    "file": "[文件]",
    "reply": "[引用]",
    "forward": "[转发消息]",
}


def telegram_cq_plain_text(source: str | Message) -> str:
    """Use the v11 codec for CQ strings, never for ordinary Telegram replies.

    The caller must explicitly supply an already-authorized reply. This
    projection does not resolve identities, forward messages, inspect media
    or other segment payloads, or produce native Telegram mentions.
    """
    if isinstance(source, str):
        if len(source) > _MAX_CQ_SOURCE_CHARS:
            msg = "CQ 格式回复超过转换长度上限。"
            raise ValueError(msg)
        source = Message(source)
    if not isinstance(source, Message):
        msg = "只接受 OneBot v11 消息或明确标记的 CQ 格式字符串。"
        raise TypeError(msg)
    return "".join(_segment_text(segment) for segment in source)


def _segment_text(segment: MessageSegment) -> str:
    if segment.is_text():
        value = segment.data.get("text")
        return value if isinstance(value, str) else ""
    if segment.type == "at":
        # Neither the numeric QQ ID nor a DTO-provided name is a verified
        # Telegram identity. The bracketed label cannot tag another account.
        return "[提及全体成员]" if segment.data.get("qq") == "all" else "[提及成员]"
    return _PLACEHOLDERS.get(segment.type, "[不支持的消息段]")
