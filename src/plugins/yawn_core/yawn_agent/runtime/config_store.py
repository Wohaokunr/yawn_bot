# ruff: noqa: TID252
"""群级 Agent 配置的 get-or-create 共享入口。"""

from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError

from ...data_models.bot_group import BotGroup
from ...data_models.group_agent_config import GroupAgentConfig
from ...data_models.group_feature import GroupFeature
from ...platform.identity import Platform
from .log import dbg


async def get_or_create_config(session: Any, group_id: int) -> GroupAgentConfig | None:
    record = await session.get(GroupAgentConfig, group_id)
    if record is None:
        record = GroupAgentConfig(group_id=group_id)
        try:
            # SAVEPOINT 只回滚这一次插入；调用方已暂存的变更（如 WebUI 同时写入的
            # GroupFeature）不能被整体 rollback 悄悄丢弃。
            async with session.begin_nested():
                session.add(record)
                await session.flush()
        except IntegrityError:
            # block=False 监听器下同一群可能并发创建；输的一方重新读取。
            dbg(f"群 {group_id} Agent 配置并发创建竞态,回滚后重新读取")
            record = await session.get(GroupAgentConfig, group_id)
        else:
            dbg(f"群 {group_id} 新建 Agent 配置记录")
    return record


async def list_agent_group_ids(session: Any) -> list[int]:
    """列出所有存在 Agent 配置的群号（含未启用群：过期数据同样需要清理）。"""

    rows = (
        await session.execute(
            select(GroupAgentConfig.group_id).order_by(GroupAgentConfig.group_id)
        )
    ).scalars()
    return [int(value) for value in rows]


def agent_switches_on(
    platform: str, config: GroupAgentConfig | None, *, feature: bool | None
) -> bool:
    """QQ 延续默认启用，其他平台必须建立群配置并显式开启群功能。"""
    default = platform == Platform.QQ
    return bool(
        (config.enabled if config else default)
        and (feature if feature is not None else default)
    )


def agent_switches_clause(config: Any, feature: Any) -> Any:
    """agent_switches_on 的 SQL 形式，用于分页前过滤与聚合。"""
    default = BotGroup.platform == Platform.QQ.value
    return and_(
        func.coalesce(config.enabled, default).is_(True),
        func.coalesce(feature.enabled, default).is_(True),
    )


async def agent_runtime_enabled(
    session: Any,
    group_id: int,
    *,
    config: GroupAgentConfig | None = None,
    platform: str = Platform.QQ,
) -> bool:
    """Agent 群级总开关。

    运行态必须同时满足专用 ``GroupAgentConfig.enabled`` 与通用群功能
    ``group_agent`` 开关。QQ 默认开启，原生接入须显式开启。任一处关闭都视为整个 Agent
    子系统停用，后台主动发言、短会话和记忆整理都必须遵守这一口径。
    """

    if config is None:
        config = await session.get(GroupAgentConfig, group_id)
    if config is not None and not bool(config.enabled):
        return False
    feature = await session.get(
        GroupFeature,
        {"group_id": group_id, "feature": "group_agent"},
    )
    return agent_switches_on(
        platform, config, feature=feature.enabled if feature else None
    )


async def set_agent_runtime_enabled(
    session: Any,
    group_id: int,
    *,
    enabled: bool,
    config: GroupAgentConfig | None = None,
) -> GroupAgentConfig | None:
    """同步写入 Agent 专用配置和通用 ``group_agent`` 群功能开关。"""

    if config is None:
        config = await get_or_create_config(session, group_id)
    if config is None:
        return None
    config.enabled = bool(enabled)
    feature = await session.get(
        GroupFeature,
        {"group_id": group_id, "feature": "group_agent"},
    )
    if feature is None:
        session.add(
            GroupFeature(
                group_id=group_id,
                feature="group_agent",
                enabled=bool(enabled),
            )
        )
    else:
        feature.enabled = bool(enabled)
    return config
