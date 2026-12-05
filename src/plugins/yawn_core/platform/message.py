"""平台无关的入站消息与纯文本出站。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal, Protocol

from .identity import ChatIdentity, IdentityKind, Platform


def _message_id(value: object) -> str:
    if not isinstance(value, str):
        msg = "消息 ID 必须是不含空白的非空字符串"
        raise TypeError(msg)
    if value == "" or value != value.strip() or any(char.isspace() for char in value):
        msg = "消息 ID 必须是不含空白的非空字符串"
        raise ValueError(msg)
    return value


class AttachmentKind(str, Enum):
    """平台无关的入站媒体种类；不表示可下载或已获取权限。"""

    PHOTO = "photo"
    VOICE = "voice"
    AUDIO = "audio"
    STICKER = "sticker"
    DOCUMENT = "document"
    VIDEO = "video"
    ANIMATION = "animation"


StickerFormat = Literal["static", "animated", "video"]


@dataclass(frozen=True, slots=True)
class Attachment:
    """只保存元数据；file_id 是平台内标识，不是下载地址。"""

    kind: AttachmentKind
    file_id: str
    size_bytes: int | None = None
    mime_type: str | None = None
    file_name: str | None = None
    sticker_format: StickerFormat | None = None
    sticker_emoji: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, AttachmentKind):
            msg = "附件种类无效"
            raise TypeError(msg)
        if (
            not isinstance(self.file_id, str)
            or not self.file_id
            or not self.file_id.isprintable()
            or any(char.isspace() for char in self.file_id)
        ):
            msg = "附件 ID 必须是不含空白的非空字符串"
            raise ValueError(msg)
        if self.size_bytes is not None and (
            type(self.size_bytes) is not int or self.size_bytes < 0
        ):
            msg = "附件大小必须是非负字节数"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class IncomingMessage:
    """一条脱离具体适配器的消息。

    私聊的会话身份就是发送者；群聊的会话身份是群，发送者仍是用户。
    两端必须属于同一平台。``text`` 保留原文，空字符串表示没有纯文本。
    """

    sender: ChatIdentity
    chat: ChatIdentity
    message_id: str
    text: str
    attachments: tuple[Attachment, ...] = ()
    reply_to_message_id: str | None = None
    forwarded: bool = False
    mention_user_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.sender, ChatIdentity) or not isinstance(
            self.chat, ChatIdentity
        ):
            msg = "sender 和 chat 必须是 ChatIdentity"
            raise TypeError(msg)
        if self.sender.kind is not IdentityKind.USER:
            msg = "发送者必须是用户身份"
            raise ValueError(msg)
        if self.sender.platform is not self.chat.platform:
            msg = "发送者与会话不在同一平台"
            raise ValueError(msg)
        if self.chat.kind is IdentityKind.USER and self.chat != self.sender:
            msg = "私聊会话必须就是发送者"
            raise ValueError(msg)
        _message_id(self.message_id)
        if not isinstance(self.text, str):
            msg = "text 必须是字符串"
            raise TypeError(msg)
        self._validate_metadata()

    def _validate_metadata(self) -> None:
        if not isinstance(self.attachments, tuple) or any(
            not isinstance(item, Attachment) for item in self.attachments
        ):
            msg = "附件必须是 Attachment 元组"
            raise TypeError(msg)
        if self.reply_to_message_id is not None:
            _message_id(self.reply_to_message_id)
        if not isinstance(self.forwarded, bool):
            msg = "转发标记必须是布尔值"
            raise TypeError(msg)
        if not isinstance(self.mention_user_ids, tuple):
            msg = "提及用户必须是 ID 元组"
            raise TypeError(msg)
        for user_id in self.mention_user_ids:
            _message_id(user_id)

    @property
    def platform(self) -> Platform:
        return self.sender.platform

    @property
    def scope(self) -> Literal["private", "group"]:
        if self.chat.kind is IdentityKind.GROUP:
            return "group"
        return "private"


@dataclass(frozen=True, slots=True)
class OutboundText:
    """发往一个用户或一个群的纯文本。"""

    target: ChatIdentity
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.target, ChatIdentity):
            msg = "target 必须是 ChatIdentity"
            raise TypeError(msg)
        if not isinstance(self.text, str):
            msg = "text 必须是字符串"
            raise TypeError(msg)
        if self.text.strip() == "":
            msg = "出站文本不能为空白"
            raise ValueError(msg)


class TextOutbound(Protocol):
    """最小纯文本出站。实现方返回平台消息 ID，不在这里访问具体适配器。"""

    async def send_text(self, message: OutboundText) -> str:
        """把 ``message.text`` 发到 ``message.target``，返回平台消息 ID。"""
        ...
