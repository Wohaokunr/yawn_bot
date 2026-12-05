"""OneBot V11 字段与平台模型的对照。

本模块只做纯映射，不读取事件对象，也不调用 OneBot API。

入站 ``incoming_from_qq``：

| OneBot 字段 | 模型 |
|---|---|
| 固定为 QQ | ``Platform.QQ`` |
| ``user_id`` / ``get_user_id()`` | ``sender``，``IdentityKind.USER`` |
| 无 ``group_id``（``PrivateMessageEvent``） | ``chat`` 与 ``sender`` 相同 |
| ``group_id``（``GroupMessageEvent``） | ``chat``，``IdentityKind.GROUP`` |
| ``message_id`` | ``message_id``，十进制字符串，负数和 0 原样保留 |
| ``get_plaintext()`` | ``text``，空字符串表示没有纯文本 |
| 可选的原始消息段 | 仅映射附件元数据、回复、转发及具体用户提及 |

``self_id`` 是机器人自己的 QQ，不进入消息。``sender.role`` 不进入本模型。

出站 ``qq_outbound_call``：

| 目标 | OneBot API |
|---|---|
| ``IdentityKind.USER`` | ``send_private_msg``，参数 ``user_id`` |
| ``IdentityKind.GROUP`` | ``send_group_msg``，参数 ``group_id`` |
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .identity import ChatIdentity, IdentityKind, Platform
from .message import Attachment, AttachmentKind, IncomingMessage, OutboundText

if TYPE_CHECKING:
    from collections.abc import Iterable


OneBotTextApi = Literal["send_private_msg", "send_group_msg"]
OneBotIdField = Literal["user_id", "group_id"]


def _qq_id(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        msg = "QQ 号必须是正整数"
        raise TypeError(msg)
    if value <= 0:
        msg = "QQ 号必须是正整数"
        raise ValueError(msg)
    return str(value)


def qq_user(user_id: int) -> ChatIdentity:
    """由 OneBot ``user_id`` 构造用户身份。"""

    return ChatIdentity(Platform.QQ, IdentityKind.USER, _qq_id(user_id))


def qq_group(group_id: int) -> ChatIdentity:
    """由 OneBot ``group_id`` 构造群身份。"""

    return ChatIdentity(Platform.QQ, IdentityKind.GROUP, _qq_id(group_id))


# Inbound file handles only. OneBot's outgoing "file" field can also accept a
# URL, a filesystem path or base64:// content; none belongs in this projection.
_HANDLE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.=-]{0,511}")
_MIME = re.compile(r"[A-Za-z0-9!#$&^_.+-]{1,64}/[A-Za-z0-9!#$&^_.+-]{1,64}")
_NUMBER = re.compile(r"(?:0|[1-9][0-9]{0,17})")
_REPLY = re.compile(r"-?(?:0|[1-9][0-9]{0,17})")
_KINDS = {
    "image": AttachmentKind.PHOTO,
    "record": AttachmentKind.VOICE,
    "video": AttachmentKind.VIDEO,
    "file": AttachmentKind.DOCUMENT,
}
_FILENAME_MAX = 255
_DECIMAL_LIMIT = 10**18


def _safe_name(value: object) -> str | None:
    if (
        isinstance(value, str)
        and 0 < len(value) <= _FILENAME_MAX
        and value.isprintable()
        and value not in {".", ".."}
        and not any(char in value for char in "/\\:")
    ):
        return value
    return None


def _decimal(value: object, pattern: re.Pattern[str]) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    if isinstance(value, int) and not -_DECIMAL_LIMIT < value < _DECIMAL_LIMIT:
        return None
    result = str(value)
    return result if pattern.fullmatch(result) else None


def _onebot_attachment(
    kind: AttachmentKind, data: Mapping[str, object]
) -> Attachment | None:
    # An explicit file_id is preferable to the adapter's legacy file handle.
    handle = data.get("file_id") or data.get("file")
    if not isinstance(handle, str) or not _HANDLE.fullmatch(handle):
        return None
    size = _decimal(data.get("file_size", data.get("size")), _NUMBER)
    mime = data.get("mime_type")
    return Attachment(
        kind=kind,
        file_id=handle,
        size_bytes=int(size) if size is not None else None,
        mime_type=mime if isinstance(mime, str) and _MIME.fullmatch(mime) else None,
        file_name=_safe_name(data.get("file_name") or data.get("name")),
    )


@dataclass(frozen=True, slots=True)
class _QQSegmentFields:
    attachments: tuple[Attachment, ...]
    reply: str | None
    forwarded: bool
    mentions: tuple[str, ...]


def _qq_segment_fields(segments: Iterable[object]) -> _QQSegmentFields:
    attachments: list[Attachment] = []
    mentions: dict[str, None] = {}
    reply = None
    forwarded = False
    for segment in segments:
        if isinstance(segment, Mapping):
            typ, data = segment.get("type"), segment.get("data")
        else:
            typ, data = getattr(segment, "type", None), getattr(segment, "data", None)
        if not isinstance(typ, str) or not isinstance(data, Mapping):
            continue
        if typ == "at":
            uid = _decimal(data.get("qq"), _NUMBER)
            if uid and uid != "0":
                mentions[uid] = None
        elif typ == "reply" and reply is None:
            reply = _decimal(data.get("id"), _REPLY)
        elif typ == "forward":
            forwarded = True  # do not expand the forwarded or quoted message
        elif kind := _KINDS.get(typ):
            if attachment := _onebot_attachment(kind, data):
                attachments.append(attachment)
    return _QQSegmentFields(tuple(attachments), reply, forwarded, tuple(mentions))


def incoming_from_qq(
    *,
    user_id: int,
    message_id: int,
    text: str,
    group_id: int | None = None,
    segments: Iterable[object] = (),
) -> IncomingMessage:
    """把 OneBot 消息字段与可选的原始消息段映射成平台消息。"""

    if isinstance(message_id, bool) or not isinstance(message_id, int):
        msg = "QQ 消息 ID 必须是整数"
        raise TypeError(msg)
    if not isinstance(text, str):
        msg = "text 必须是字符串"
        raise TypeError(msg)
    sender = qq_user(user_id)
    chat = sender if group_id is None else qq_group(group_id)
    fields = _qq_segment_fields(segments)
    return IncomingMessage(
        sender=sender,
        chat=chat,
        message_id=str(message_id),
        text=text,
        attachments=fields.attachments,
        reply_to_message_id=fields.reply,
        forwarded=fields.forwarded,
        mention_user_ids=fields.mentions,
    )


@dataclass(frozen=True, slots=True)
class QQOutboundCall:
    """一次尚未发出的 OneBot 纯文本调用。"""

    api: OneBotTextApi
    id_field: OneBotIdField
    target_id: int
    text: str


def _canonical_qq_id(platform_id: str) -> int:
    try:
        target_id = int(platform_id)
    except ValueError as exc:
        msg = "QQ 平台内 ID 必须是十进制正整数"
        raise ValueError(msg) from exc
    if target_id <= 0 or str(target_id) != platform_id:
        msg = "QQ 平台内 ID 必须是十进制正整数"
        raise ValueError(msg)
    return target_id


def qq_outbound_call(message: OutboundText) -> QQOutboundCall:
    """把平台纯文本翻译成对应的 OneBot 发送参数。不访问网络。"""

    if not isinstance(message, OutboundText):
        msg = "message 必须是 OutboundText"
        raise TypeError(msg)
    target = message.target
    if target.platform is not Platform.QQ:
        msg = "只能映射 QQ 身份"
        raise ValueError(msg)
    target_id = _canonical_qq_id(target.platform_id)
    if target.kind is IdentityKind.USER:
        return QQOutboundCall(
            api="send_private_msg",
            id_field="user_id",
            target_id=target_id,
            text=message.text,
        )
    return QQOutboundCall(
        api="send_group_msg",
        id_field="group_id",
        target_id=target_id,
        text=message.text,
    )
