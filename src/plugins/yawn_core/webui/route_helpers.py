# ruff: noqa: TID252
"""Small route-level helpers shared across WebUI API modules."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status
from nonebot_plugin_orm import get_session
from sqlalchemy import String, or_, select

from ..data_models.bot_group import BotGroup
from ..data_models.bot_user import BotUser
from ..permission import managed_features
from ..platform import runtime

if TYPE_CHECKING:
    from collections.abc import Callable


def search_clause(search: str, *columns: Any, platform_id: Any = None) -> Any | None:
    if not search:
        return None
    parts = [column.icontains(search, autoescape=True) for column in columns[:-1]]
    parts.append(columns[-1].cast(String).contains(search, autoescape=True))
    if platform_id is not None:
        parts.append(platform_id == search)
    return or_(*parts)


def _require_platform(platform: str) -> None:
    if platform not in runtime.active_platforms():
        raise HTTPException(
            status.HTTP_409_CONFLICT, "所属平台未接入，请先检查平台连接"
        )


def require_feature_scope(
    feature: str, platform: str, *, private: bool = False
) -> None:
    _require_platform(platform)
    if feature not in managed_features(platform, private=private):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "此平台或会话未提供该功能")


async def require_group(session: Any, group_id: int) -> BotGroup:
    group = await session.get(BotGroup, group_id)
    if group is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "群不存在")
    _require_platform(group.platform)
    return group


async def require_user(session: Any, user_id: int) -> BotUser:
    user = await session.get(BotUser, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "用户不存在")
    _require_platform(user.platform)
    return user


# WebUI 乐观锁写入的进程内互斥：版本校验与写入提交必须在同一临界区内，
# 否则两个持有同一旧版本的请求会先后通过校验并互相覆盖。Bot 为单进程，
# 管理端写入频率很低，一把全局锁足够且不会死锁（临界区内不再嵌套获取）。
optimistic_write_lock = asyncio.Lock()


def check_version(
    row: Any,
    supplied: str | None,
    *,
    version_of: Callable[[Any], str | None],
) -> None:
    current = version_of(row)
    if current != supplied:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "配置已被其他操作修改，请刷新后重试"
        )


async def group_display_names(group_ids: set[int]) -> dict[str, str]:
    if not group_ids:
        return {}
    try:
        async with get_session() as session:
            rows = await session.execute(
                select(BotGroup.group_id, BotGroup.group_name).where(
                    BotGroup.group_id.in_(group_ids)
                )
            )
            return {str(group_id): name for group_id, name in rows if name}
    except Exception:  # noqa: BLE001
        return {}


def parse_entity_id(text: str) -> int | None:
    """数据库内部主键是有符号 BIGINT，负数也可能是有效的跨平台记录。"""
    if not text.removeprefix("-").isdecimal() or len(text) > 20:  # noqa: PLR2004
        return None
    value = int(text)
    return value if value and -(2**63) <= value < 2**63 else None


def entity_ids(values: list[str]) -> list[int]:
    ids = [parse_entity_id(raw.strip()) for raw in values]
    if None in ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择有效的记录编号")
    return list(dict.fromkeys(value for value in ids if value is not None))


def require_entity_id(text: str) -> int:
    value = parse_entity_id(text.strip())
    if value is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "请输入有效的记录编号"
        )
    return value


def parse_group_ids(values: list[str], field: str) -> list[int]:
    result: list[int] = []
    for raw in values:
        text = str(raw).strip()
        if not text:
            continue
        value = parse_entity_id(text)
        if value is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"{field} 里有无效的群编号：{text[:20]}",
            )
        if value not in result:
            result.append(value)
    return result
