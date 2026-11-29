"""BotUser / BotGroup 上的平台身份。

``user_id`` / ``group_id`` 仍是内部主键。存量 QQ 行里它等于原来的 QQ 号，
因此已有外键和 ``session.get(BotUser, qq)`` 不用改。跨平台身份是
``platform`` + ``platform_id``（对应 ``ChatIdentity``，种类由所在表决定）。
QQ 与 Telegram 可以共用同一个平台内 ID，内部主键不同，所以不是同一个人。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..platform.identity import ChatIdentity, IdentityKind, Platform  # noqa: TID252

QQ = Platform.QQ.value


def stamp_qq_identity(target: Any, id_attr: str) -> None:
    """插入时补上平台。没写平台的行是 QQ，平台内 ID 用内部主键的十进制。"""

    platform = getattr(target, "platform", None) or QQ
    if isinstance(platform, Platform):
        platform = platform.value
    target.platform = str(platform)
    current = getattr(target, "platform_id", None)
    if isinstance(current, str) and current != "":
        return
    if target.platform != QQ:
        msg = "非 QQ 身份必须提供 platform_id"
        raise ValueError(msg)
    target.platform_id = str(getattr(target, id_attr))


def user_identity(row: Any) -> ChatIdentity:
    return ChatIdentity(Platform(row.platform), IdentityKind.USER, row.platform_id)


def group_identity(row: Any) -> ChatIdentity:
    return ChatIdentity(Platform(row.platform), IdentityKind.GROUP, row.platform_id)


def _canonical_qq(platform_id: str) -> int:
    if not platform_id.isdigit():
        msg = "QQ 平台内 ID 必须是十进制正整数"
        raise ValueError(msg)
    number = int(platform_id)
    if number <= 0 or str(number) != platform_id:
        msg = "QQ 平台内 ID 必须是十进制正整数"
        raise ValueError(msg)
    return number


async def _allocate_internal_id(session: Any, column: Any) -> int:
    used = set((await session.scalars(select(column))).all())
    return min((item for item in used if item < 0), default=0) - 1


async def ensure_user(session: Any, identity: ChatIdentity) -> Any:
    """按 ChatIdentity 找到或创建用户。QQ 的内部主键就是 QQ 号。"""

    from .bot_user import BotUser

    if identity.kind is not IdentityKind.USER:
        msg = "需要用户身份"
        raise ValueError(msg)
    found = await session.scalar(
        select(BotUser).where(
            BotUser.platform == identity.platform.value,
            BotUser.platform_id == identity.platform_id,
        )
    )
    if found is not None:
        return found
    if identity.platform is Platform.QQ:
        user_id = _canonical_qq(identity.platform_id)
        taken = await session.get(BotUser, user_id)
        if taken is not None:
            msg = "这个内部 ID 已被其他身份占用"
            raise ValueError(msg)
    else:
        user_id = await _allocate_internal_id(session, BotUser.user_id)
    row = BotUser(
        user_id=user_id,
        platform=identity.platform.value,
        platform_id=identity.platform_id,
    )
    session.add(row)
    await session.flush()
    return row


async def ensure_group(session: Any, identity: ChatIdentity) -> Any:
    """按 ChatIdentity 找到或创建群。QQ 的内部主键就是群号。"""

    from .bot_group import BotGroup

    if identity.kind is not IdentityKind.GROUP:
        msg = "需要群身份"
        raise ValueError(msg)
    found = await session.scalar(
        select(BotGroup).where(
            BotGroup.platform == identity.platform.value,
            BotGroup.platform_id == identity.platform_id,
        )
    )
    if found is not None:
        return found
    if identity.platform is Platform.QQ:
        group_id = _canonical_qq(identity.platform_id)
        taken = await session.get(BotGroup, group_id)
        if taken is not None:
            msg = "这个内部 ID 已被其他身份占用"
            raise ValueError(msg)
    else:
        group_id = await _allocate_internal_id(session, BotGroup.group_id)
    row = BotGroup(
        group_id=group_id,
        platform=identity.platform.value,
        platform_id=identity.platform_id,
    )
    session.add(row)
    await session.flush()
    return row
