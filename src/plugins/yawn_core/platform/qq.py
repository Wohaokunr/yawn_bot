"""OneBot V11 字段与平台模型的对照。

本模块只做纯映射，不读取事件对象，也不调用 OneBot API。

入站 ``incoming_from_qq``：

| OneBot 字段 | 模型 |
|---|---|
| 固定为 QQ | ``Platform.QQ`` |
| ``user_id`` / ``get_user_id()`` | ``sender``，``IdentityKind.USER`` |
| 无 ``group_id``（``PrivateMessageEvent``） | ``chat`` 与 ``sender`` 相同 |
| ``group_id``（``GroupMessageEvent``） | ``chat``，``IdentityKind.GROUP`` |
| ``message_id`` | ``message_id``，十进制字符串 |
| ``get_plaintext()`` | ``text``，空字符串表示没有纯文本 |

``self_id`` 是机器人自己的 QQ，不进入消息。``sender.role`` 不进入本模型。

出站 ``qq_outbound_call``：

| 目标 | OneBot API |
|---|---|
| ``IdentityKind.USER`` | ``send_private_msg``，参数 ``user_id`` |
| ``IdentityKind.GROUP`` | ``send_group_msg``，参数 ``group_id`` |
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .identity import ChatIdentity, IdentityKind, Platform
from .message import IncomingMessage, OutboundText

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


def incoming_from_qq(
    *,
    user_id: int,
    message_id: int,
    text: str,
    group_id: int | None = None,
) -> IncomingMessage:
    """把一条 OneBot 消息事件的标量字段收成平台消息。"""

    if isinstance(message_id, bool) or not isinstance(message_id, int):
        msg = "QQ 消息 ID 必须是正整数"
        raise TypeError(msg)
    if message_id <= 0:
        msg = "QQ 消息 ID 必须是正整数"
        raise ValueError(msg)
    if not isinstance(text, str):
        msg = "text 必须是字符串"
        raise TypeError(msg)
    sender = qq_user(user_id)
    chat = sender if group_id is None else qq_group(group_id)
    return IncomingMessage(
        sender=sender,
        chat=chat,
        message_id=str(message_id),
        text=text,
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
    if target.kind is IdentityKind.GROUP:
        return QQOutboundCall(
            api="send_group_msg",
            id_field="group_id",
            target_id=target_id,
            text=message.text,
        )
    msg = "未知的身份种类"
    raise ValueError(msg)
