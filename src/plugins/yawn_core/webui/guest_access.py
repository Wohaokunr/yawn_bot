# ruff: noqa: TID252
"""Persistent WebUI guest access policy helpers."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot_plugin_orm import get_session
from sqlalchemy import func, select

from ..data_models.bot_group import BotGroup
from ..data_models.guest_access import GuestAccessConfig, GuestGroupAccess
from ..data_models.timeutil import beijing_now
from ..platform.runtime import active_platforms

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

_CONFIG_ID = 1
_CREDENTIAL_DOMAIN = b"YawnBot WebUI guest credential\0"


@dataclass(frozen=True, slots=True)
class GuestPolicySnapshot:
    enabled: bool
    credential_configured: bool
    credential_version: int
    authorized_group_count: int
    updated_at: datetime | None


def hash_guest_credential(value: str) -> str:
    return hashlib.sha256(_CREDENTIAL_DOMAIN + value.encode("utf-8")).hexdigest()


def generate_guest_credential() -> str:
    # 32 random bytes ~= 256 bits. Prefix makes the one-time code recognizable.
    return f"guest_{secrets.token_urlsafe(32)}"


def credential_matches(value: str, expected_hash: str | None) -> bool:
    if not expected_hash:
        return False
    supplied_hash = hash_guest_credential(value)
    return hmac.compare_digest(supplied_hash, expected_hash)


def apply_enabled(config: GuestAccessConfig, *, enabled: bool) -> None:
    if config.enabled and not enabled:
        config.credential_version = int(config.credential_version) + 1
    config.enabled = enabled
    config.updated_at = beijing_now()


def apply_new_credential(config: GuestAccessConfig, credential: str) -> None:
    config.credential_hash = hash_guest_credential(credential)
    config.credential_version = int(config.credential_version) + 1
    config.updated_at = beijing_now()


async def get_config(db: AsyncSession) -> GuestAccessConfig | None:
    return await db.get(GuestAccessConfig, _CONFIG_ID)


async def get_or_create_config(db: AsyncSession) -> GuestAccessConfig:
    row = await get_config(db)
    if row is not None:
        return row
    row = GuestAccessConfig(id=_CONFIG_ID, enabled=False, credential_version=0)
    db.add(row)
    await db.flush()
    return row


def guest_groups_query(*, manage: bool = False) -> Select[tuple[BotGroup, int]]:
    """平台切换暂时隐藏原有授权，切回来后仍可按原策略访问。"""
    return (
        select(BotGroup, GuestGroupAccess.group_id)
        .select_from(BotGroup)
        .join(
            GuestGroupAccess,
            GuestGroupAccess.group_id == BotGroup.group_id,
            isouter=manage,
        )
        .where(BotGroup.platform.in_(active_platforms()))
    )


async def policy_snapshot(db: AsyncSession) -> GuestPolicySnapshot:
    row = await get_config(db)
    count = int(
        await db.scalar(guest_groups_query().with_only_columns(func.count())) or 0
    )
    if row is None:
        return GuestPolicySnapshot(
            enabled=False,
            credential_configured=False,
            credential_version=0,
            authorized_group_count=count,
            updated_at=None,
        )
    return GuestPolicySnapshot(
        enabled=bool(row.enabled),
        credential_configured=bool(row.credential_hash),
        credential_version=int(row.credential_version),
        authorized_group_count=count,
        updated_at=row.updated_at,
    )


async def authenticate_guest_credential(value: str) -> GuestPolicySnapshot | None:
    async with get_session() as db:
        row = await get_config(db)
        if (
            row is None
            or not row.enabled
            or not credential_matches(value, row.credential_hash)
        ):
            return None
        return await policy_snapshot(db)


async def guest_session_is_current(credential_version: int | None) -> bool:
    if credential_version is None:
        return False
    async with get_session() as db:
        row = await get_config(db)
        return bool(
            row is not None
            and row.enabled
            and row.credential_hash
            and int(row.credential_version) == credential_version
        )


async def guest_group_is_allowed(group_id: int) -> bool:
    async with get_session() as db:
        row = await get_config(db)
        if row is None or not row.enabled or not row.credential_hash:
            return False
        query = guest_groups_query().where(BotGroup.group_id == group_id)
        return await db.scalar(query.with_only_columns(BotGroup.group_id)) is not None
