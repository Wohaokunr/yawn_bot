"""平台无关的身份与消息。"""

from .identity import ChatIdentity, IdentityKind, Platform
from .message import (
    Attachment,
    AttachmentKind,
    IncomingMessage,
    OutboundText,
    TextOutbound,
)
from .qq import QQOutboundCall, incoming_from_qq, qq_group, qq_outbound_call, qq_user

__all__ = [
    "Attachment",
    "AttachmentKind",
    "ChatIdentity",
    "IdentityKind",
    "IncomingMessage",
    "OutboundText",
    "Platform",
    "QQOutboundCall",
    "TextOutbound",
    "incoming_from_qq",
    "qq_group",
    "qq_outbound_call",
    "qq_user",
]
