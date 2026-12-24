# ruff: noqa: TID252,C901
"""定时整理与清理。群聊发言调度不负责处理记忆积压。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

from nonebot import logger
from nonebot_plugin_orm import get_session
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from ...data_models.group_agent_config import GroupAgentConfig
from ...data_models.group_agent_message import GroupAgentMessage
from ..adapters.telegram.group.retention import (
    expire_telegram_group_messages,
    is_telegram_raw_only_group,
    telegram_group_compaction_receiver,
)
from ..context.models import now_beijing
from ..media.inputs import cleanup_media_cache
from ..runtime.config_store import agent_runtime_enabled, list_agent_group_ids
from ..runtime.log import dbg, dbg_exc
from .access import flush_access
from .bot_bond import decay_stale_bonds
from .compaction import (
    compact_group_memory_backlog,
    decay_stale_relations,
    memory_retry_due,
    record_memory_failure,
)
from .consolidation import consolidate_weekly_summaries
from .scope import receiver_cursor

MEMORY_TRIGGER_COUNT = 16
_MEMORY_MAX_PENDING_AGE = timedelta(minutes=8)


async def memory_due(
    session: Any, group_id: int, now: datetime, *, force: bool
) -> bool:
    config = await session.get(GroupAgentConfig, group_id)
    if (
        config is None
        or not await agent_runtime_enabled(session, group_id, config=config)
        or not memory_retry_due(config, now)
    ):
        return False
    clauses = [GroupAgentMessage.group_id == group_id]
    pending = GroupAgentMessage.id > int(config.last_compacted_message_id or 0)
    if await is_telegram_raw_only_group(session, group_id):
        receiver = await telegram_group_compaction_receiver(session, group_id)
        if receiver is None:
            return False
        pending = (await receiver_cursor(session, receiver)).pending()
        clauses.append(GroupAgentMessage.bot_id == receiver.bot_id)
    if force or config.memory_rebuild_required:
        return True
    # 不按 expires_at 过滤：过期但未整理的消息被 purge 保留等待重试，
    # 它们同样要计入触发条件，否则调度器永远不会为它们发起整理。
    count, oldest = (
        await session.execute(
            select(
                func.count(GroupAgentMessage.id),
                func.min(GroupAgentMessage.received_at),
            ).where(
                *clauses,
                pending,
            )
        )
    ).one()
    return int(count or 0) >= MEMORY_TRIGGER_COUNT or bool(
        oldest and oldest <= now - _MEMORY_MAX_PENDING_AGE
    )


async def _compact_one(group_id: int, now: datetime) -> None:
    try:
        async with get_session() as session:
            config = await session.get(GroupAgentConfig, group_id)
            if config is None or not await agent_runtime_enabled(
                session, group_id, config=config
            ):
                dbg(f"群 {group_id} 记忆整理跳过: Agent 总开关已关闭")
                return
            # 重建或离线后积压较多时，一次调度内连续推进多个批次。
            await compact_group_memory_backlog(session, group_id, now=now)
    except Exception as exc:  # noqa: BLE001
        logger.exception("群 %s Agent 记忆整理失败", group_id)
        dbg_exc(f"群 {group_id} 定时记忆整理异常")
        # 模型失败由 memory.py 在原事务中记录；这里兜住连接、ORM 等意外
        # 异常，确保 WebUI 仍能看到可靠失败状态并按统一退避重试。
        try:
            async with get_session() as status_session:
                await record_memory_failure(
                    status_session,
                    group_id,
                    f"整理异常: {type(exc).__name__}",
                    now=now,
                )
        except Exception:  # noqa: BLE001
            logger.exception("群 %s Agent 记忆失败状态写入失败", group_id)


async def compact_tick(*, force: bool = False, cleanup: bool = False) -> None:
    """按数量或最老消息年龄触发近实时整理；每日任务强制扫尾。"""

    try:
        async with get_session() as session:
            flushed = await flush_access(session, now=now_beijing())
            if flushed:
                await session.commit()
                dbg(f"记忆召回计数落库: {flushed} 条")
    except Exception:  # noqa: BLE001
        # 召回计数只是排序/续期信号，失败不能阻断整理。
        logger.exception("Agent 记忆召回计数落库失败")
    async with get_session() as session:
        group_ids = await list_agent_group_ids(session)
        due = [
            group_id
            for group_id in group_ids
            if await memory_due(session, group_id, now_beijing(), force=force)
        ]
    dbg(f"定时记忆整理扫描: 群={group_ids} 待执行={due} force={force}")
    if due:
        await asyncio.gather(
            *(_compact_one(group_id, now_beijing()) for group_id in due)
        )
    if cleanup:
        try:
            async with get_session() as session:
                compacting = [
                    (receiver.group_id, receiver.bot_id)
                    for gid in group_ids
                    if (
                        receiver := await telegram_group_compaction_receiver(
                            session, gid
                        )
                    )
                    is not None
                    and await agent_runtime_enabled(session, gid)
                ]
                await expire_telegram_group_messages(
                    session, now_beijing(), compacting_receivers=compacting
                )
        except SQLAlchemyError:
            logger.warning("Telegram 群聊过期原始消息清理失败")
        for group_id in group_ids:
            try:
                async with get_session() as session:
                    config = await session.get(GroupAgentConfig, group_id)
                    if (
                        config is None
                        or await is_telegram_raw_only_group(session, group_id)
                        or not await agent_runtime_enabled(
                            session, group_id, config=config
                        )
                    ):
                        continue
                    merged = await consolidate_weekly_summaries(
                        session, group_id, now=now_beijing()
                    )
                    if merged:
                        dbg(f"群 {group_id} 周摘要合并: {merged} 周")
            except Exception:  # noqa: BLE001
                logger.exception("群 %s Agent 周摘要合并失败", group_id)
        try:
            async with get_session() as session:
                # 每日一次把沉寂超过 90 天的自动关系边置信度衰减落库，
                # 与读取侧分段降权互补；放在每日任务避免整理路径写放大。
                decayed = await decay_stale_relations(session, now_beijing())
                if decayed:
                    dbg(f"每日关系衰减: 更新 {decayed} 条陈旧 auto 边")
                # Bot 与成员的关系同步做一次：久未互动的好感回落、阶段重算。
                bonds_touched = await decay_stale_bonds(session, now_beijing())
                if bonds_touched:
                    dbg(f"每日 Bot 关系衰减: 更新/删除 {bonds_touched} 条")
                await session.commit()
            # 媒体清理单独使用事务：cleanup_media_cache 只有在 DB 删除提交
            # 成功后才删磁盘文件，不能和关系衰减共享一个未提交事务。
            async with get_session() as media_session:
                await cleanup_media_cache(media_session)
        except Exception:  # noqa: BLE001
            logger.exception("Agent 每日缓存/关系衰减清理失败")
            dbg_exc("每日媒体缓存清理异常")
