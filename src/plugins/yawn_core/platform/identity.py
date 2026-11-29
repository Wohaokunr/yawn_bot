"""平台无关身份。

身份由平台、身份种类和平台内 ID 组成。QQ 的用户号与群号是两套命名空间；
QQ 与 Telegram 上相同的数字也不是同一个人。这里不做跨平台绑定。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Platform(str, Enum):
    """消息平台。成员值是稳定标识。"""

    QQ = "qq"
    TELEGRAM = "telegram"


class IdentityKind(str, Enum):
    """平台内 ID 的命名空间。相同数字的用户和群不是同一个身份。"""

    USER = "user"
    GROUP = "group"


def _platform_id(value: object) -> str:
    if not isinstance(value, str):
        msg = "平台内 ID 必须是不含空白的非空字符串"
        raise TypeError(msg)
    if value == "" or value != value.strip() or any(char.isspace() for char in value):
        msg = "平台内 ID 必须是不含空白的非空字符串"
        raise ValueError(msg)
    return value


@dataclass(frozen=True, slots=True)
class ChatIdentity:
    """一个平台上的用户或群。"""

    platform: Platform
    kind: IdentityKind
    platform_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.platform, Platform):
            msg = "platform 必须是 Platform"
            raise TypeError(msg)
        if not isinstance(self.kind, IdentityKind):
            msg = "kind 必须是 IdentityKind"
            raise TypeError(msg)
        _platform_id(self.platform_id)
