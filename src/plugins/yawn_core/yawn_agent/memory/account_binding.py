# ruff: noqa: TID252
"""双端私聊验证，只关联个人事实。登录、权限和平台主键不参与合并。"""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError

from src.plugins.yawn_core.data_models.bot_user import BotUser
from src.plugins.yawn_core.data_models.memory_account import MemoryAccount
from src.plugins.yawn_core.permission import check_feature_permission
from src.plugins.yawn_core.private_chat_bridge import PRIVATE_MEMORY_SCOPE
from src.plugins.yawn_core.telegram_private_access import telegram_private_allowed
from src.yawn_binding import BIND, BINDING_CODE, CONFIRM, STATUS, UNBIND

from . import link as memory_link

_TTL = 300
_MAX_PENDING = 512
_PAIR_SIZE = 2
_INVALID = "验证未通过或已过期。请用自己的两个账号重新发起 /绑定账号。"
_DISCLOSURE = (
    "绑定后，两端私聊共享本人明确让 Agent 记住的资料。"
    "任一端要求忘记也会删除对应的共享资料。不会共享聊天原文、个人笔记、群权限或登录凭据。"
    "验证码只在自己的两个私聊里使用。"
)


@dataclass(frozen=True, slots=True, repr=False)
class Owner:
    user_id: int
    platform: str
    platform_id: str
    scope: str

    @classmethod
    def qq(cls, uid: int) -> Owner:
        return cls(uid, "qq", str(uid), PRIVATE_MEMORY_SCOPE)

    @classmethod
    def telegram(cls, uid: int, native: str, bot_id: int) -> Owner:
        return cls(uid, "telegram", native, personal_fact_scope(bot_id))

    @classmethod
    def from_row(cls, row: MemoryAccount) -> Owner:
        return cls(row.user_id, row.platform, row.platform_id, row.scope)

    def label(self) -> str:
        return f"{self.platform} · 尾号 {self.platform_id[-4:]}"


def personal_fact_scope(bot_id: int) -> str:
    return f"ta{bot_id:014x}"


@dataclass(frozen=True, slots=True)
class _Pending:
    initiator: Owner
    expires: float
    peer: Owner | None = None


# 验证码只保留摘要。两个步骤都必须在同一进程内完成，重启即失效。
_pending: dict[bytes, _Pending] = {}


def _digest(code: str) -> bytes:
    return hashlib.sha256(code.encode()).digest()


def _issue(challenge: _Pending) -> str:
    if len(_pending) >= _MAX_PENDING:
        _pending.pop(next(iter(_pending)))
    code = "ybm_" + secrets.token_hex(12)
    _pending[_digest(code)] = challenge
    return code


def _cancel(owner: Owner) -> bool:
    cancelled = False
    now = time.monotonic()
    for key, item in list(_pending.items()):
        if item.expires <= now:
            del _pending[key]
        elif owner in (item.initiator, item.peer):
            del _pending[key]
            cancelled = True
    return cancelled


async def _authorized(db: Any, owner: Owner) -> bool:
    identity = select(BotUser.user_id).where(
        BotUser.user_id == owner.user_id,
        BotUser.platform == owner.platform,
        BotUser.platform_id == owner.platform_id,
    )
    if await db.scalar(identity) is None:
        return False
    if not await check_feature_permission(owner.user_id, None, "ai_chat", db):
        return False
    if owner.platform == "qq":
        return owner == Owner.qq(owner.user_id)
    if owner.platform == "telegram":
        from ..adapters.telegram.private.pilot_bootstrap import memory_enrolled
        from .filters import private_receiver

        if not private_receiver(owner.scope):
            return False
        bot = int(owner.scope.removeprefix("ta"), 16)
        return memory_enrolled(bot, owner.platform_id, owner.user_id) and (
            await telegram_private_allowed(db, bot, int(owner.platform_id))
        )
    return False


async def linked_owners(db: Any, user_id: int, scope: str) -> list[Owner]:
    """Read through the current mapping on every turn, including revocation checks."""

    if not memory_link.enabled():
        return []
    try:
        current = await db.get(MemoryAccount, user_id, populate_existing=True)
    except OperationalError as exc:
        if "no such table: yawn_core_memoryaccount" in str(exc):
            return []
        raise
    if current is None or current.scope != scope:
        return []
    if not await _authorized(db, Owner.from_row(current)):
        return []
    rows = (
        await db.scalars(
            select(MemoryAccount)
            .where(
                MemoryAccount.person_id == current.person_id,
                MemoryAccount.user_id != user_id,
            )
            .order_by(MemoryAccount.platform)
        )
    ).all()
    return [
        owner for row in rows if await _authorized(db, owner := Owner.from_row(row))
    ]


async def _bind(db: Any, owner: Owner, peer: Owner) -> str:
    if not await _authorized(db, peer):
        return _INVALID
    rows = (
        await db.scalars(
            select(MemoryAccount)
            .where(MemoryAccount.user_id.in_([owner.user_id, peer.user_id]))
            .with_for_update()
        )
    ).all()
    existing = {Owner.from_row(row) for row in rows}
    if len(rows) > 1 or not existing.issubset({owner, peer}):
        return "已有绑定，请先在原账号查看 /绑定状态 或解除绑定。"
    person = rows[0].person_id if rows else secrets.token_hex(16)
    for item in {owner, peer} - existing:
        db.add(
            MemoryAccount(
                person_id=person,
                user_id=item.user_id,
                platform=item.platform,
                platform_id=item.platform_id,
                scope=item.scope,
            )
        )
    await db.commit()
    _cancel(owner)
    _cancel(peer)
    return f"已绑定 {peer.label()}。{_DISCLOSURE} 发 /解除绑定 可停止共享。"


async def _manage(db: Any, owner: Owner, action: str) -> str:
    row = await db.get(MemoryAccount, owner.user_id)
    cancelled = action == UNBIND and _cancel(owner)
    if row is None or Owner.from_row(row) != owner:
        if cancelled:
            return "已取消待确认的账号绑定，验证码已失效。"
        return "当前私聊没有绑定其他账号。发 /绑定账号 开始。"
    if action == STATUS:
        peers = await linked_owners(db, owner.user_id, owner.scope)
        if not peers:
            return (
                "绑定记录仍在，跨平台共享已暂停。"
                "请检查两端的私聊记忆权限，或发 /解除绑定。"
            )
        linked = "、".join(peer.label() for peer in peers)
        return f"已关联 {linked}。{_DISCLOSURE} 发 /解除绑定 可停止共享。"
    rows = (
        await db.scalars(
            select(MemoryAccount)
            .where(MemoryAccount.person_id == row.person_id)
            .with_for_update()
        )
    ).all()
    statement = delete(MemoryAccount).where(MemoryAccount.person_id == row.person_id)
    if len(rows) > _PAIR_SIZE:
        statement = statement.where(MemoryAccount.user_id == owner.user_id)
    await db.execute(statement)
    await db.commit()
    return "已解除当前账号绑定。各端保留自己的原始资料，不再跨端读取。"


async def handle_binding(db: Any, owner: Owner, text: str) -> str:  # noqa: PLR0911
    """调用方只传当前已验证的、未转发的本人私聊事件。"""

    command, *args = text.split()
    try:
        if command in {STATUS, UNBIND} and not args:
            return await _manage(db, owner, command)
        if not memory_link.enabled() or not await _authorized(db, owner):
            return "当前账号尚未启用私聊记忆，无法绑定。"
        if command == BIND and not args:
            _cancel(owner)
            code = _issue(_Pending(owner, time.monotonic() + _TTL))
            return f"{_DISCLOSURE}\n5 分钟内，在另一平台私聊发送\n{BIND} {code}"
        if len(args) != 1 or not BINDING_CODE.fullmatch(args[0]):
            return _INVALID
        digest = _digest(args[0])
        item = _pending.get(digest)
        if item is None or item.expires <= time.monotonic():
            return _INVALID
        if (
            command == BIND
            and item.peer is None
            and item.initiator.platform != owner.platform
        ):
            del _pending[digest]
            _cancel(owner)
            code = _issue(_Pending(item.initiator, item.expires, owner))
            return (
                f"{_DISCLOSURE}\n请核对发起账号 {item.initiator.label()}。"
                f"确认是本人后，回到发起端私聊发送\n{CONFIRM} {code}"
            )
        if command == CONFIRM and item.initiator == owner and item.peer is not None:
            del _pending[digest]
            return await _bind(db, owner, item.peer)
    except IntegrityError:
        await db.rollback()
        return "账号已关联，或同一平台已有账号。请查看 /绑定状态。"
    except SQLAlchemyError:
        await db.rollback()
        return "暂时无法读取绑定记录，请检查数据库迁移后重试。"
    return _INVALID
