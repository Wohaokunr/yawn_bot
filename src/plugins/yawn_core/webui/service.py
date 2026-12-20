# ruff: noqa: FBT001,TC001,TC002,TID252
"""WebUI 查询与写入服务。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from nonebot import get_adapters
from nonebot_plugin_orm import get_session
from sqlalchemy import String, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import loaded_sub_plugin
from ..data_models.agent_audit import AgentAudit
from ..data_models.agent_memory import AgentMemory, AgentRelation
from ..data_models.bot_group import BotGroup
from ..data_models.bot_user import BotUser
from ..data_models.global_user_feature import GlobalUserFeature
from ..data_models.group_agent_config import GroupAgentConfig, default_tool_allowlist
from ..data_models.group_agent_message import GroupAgentMessage
from ..data_models.group_feature import GroupFeature
from ..data_models.guest_access import GuestGroupAccess
from ..data_models.scheduled_reminder import ScheduledReminder
from ..data_models.user_feature import UserFeature
from ..data_models.user_group import UserGroup
from ..data_models.web_admin_audit import WebAdminAudit
from ..game_registry import game_module
from ..llm import decision_request, resolve_llm_request, resolve_provider
from ..metrics import ai_health_snapshot, snapshot_metrics, summarize_ai_metrics
from ..permission import managed_features
from ..platform.identity import Platform
from ..platform.qq_bots import get_qq_bots as get_bots
from ..platform.runtime import active_platforms, platform_rows
from ..yawn_agent import conversation as _conversation_runtime
from ..yawn_agent import idle_warmup as _idle_warmup
from ..yawn_agent import turn_intake as _turn_intake
from ..yawn_agent.activity import warmup_state as _warmup_state
from ..yawn_agent.audit_outcome import classify_audit_result
from ..yawn_agent.bot_bond import bond_summary, prefetch_bonds
from ..yawn_agent.config_store import (
    agent_runtime_enabled,
    agent_switches_clause,
    agent_switches_on,
    get_or_create_config,
    set_agent_runtime_enabled,
)
from ..yawn_agent.conversation import current_conversation
from ..yawn_agent.emotion import emotion_public_state
from ..yawn_agent.group_memory_scope import summary_visible_to_group
from ..yawn_agent.memory import compacting_group_count, is_memory_compacting
from ..yawn_agent.memory_access import pending_access_count
from ..yawn_agent.memory_hygiene import reject_reason
from ..yawn_agent.persona import (
    PERSONA_PROMPT_TOKEN_LIMIT,
    PERSONA_SCHEMA_VERSION,
    effective_persona_card,
    global_persona,
    group_persona_card,
    persona_behavior,
    persona_card_summary,
    persona_preset_payloads,
    persona_prompt_tokens,
    persona_source_label,
    persona_summary,
    prompt_persona,
    resolve_persona,
    resolve_persona_source,
)
from ..yawn_agent.social_memory import group_positions
from ..yawn_agent.telegram_group_capabilities import telegram_group_status
from .agent_route_helpers import (
    GroupVisibility,
    group_visibility,
    visible_message_clauses,
)
from .guest_access import guest_groups_query
from .route_helpers import require_group, require_user, search_clause

# 全库约定 naive datetime 为北京时间（UTC+8），序列化时必须按此时区标注，
# 否则前端会把库里的北京时间当作 UTC 显示，整体偏移 8 小时。
BEIJING_TZ = timezone(timedelta(hours=8))


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=BEIJING_TZ)
    return value.isoformat()


# 乐观锁版本号：只取管理员可编辑字段的内容摘要，而不是 updated_at。
# updated_at 只有秒级精度（同一秒内两个旧版本写入都能通过），且 Bot 运行时
# 写用量计数器等字段也会刷新它，导致无关的 409。版本号对前端是不透明字符串。
AGENT_CONFIG_VERSION_FIELDS = (
    "enabled",
    "reply_trigger_enabled",
    "explicit_wakeup_enabled",
    "proactive_enabled",
    "proactive_probability",
    "proactive_active_enabled",
    "short_conversation_enabled",
    "proactive_active_probability",
    "proactive_active_window_minutes",
    "idle_threshold_minutes",
    "cooldown_minutes",
    "daily_limit",
    "raw_retention_days",
    "cross_group_visibility",
    "media_cache_enabled",
    "admin_tool_daily_limit",
    "critical_tool_daily_limit",
    "tool_allowlist",
)
PERSONA_VERSION_FIELDS = ("persona_enabled", "persona_version", "persona_profile")
MEMORY_VERSION_FIELDS = ("content", "salience", "confidence", "expires_at")


def content_version(row: Any, fields: tuple[str, ...]) -> str | None:
    if row is None:
        return None
    payload = json.dumps(
        [getattr(row, field, None) for field in fields],
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def agent_config_version(row: Any) -> str | None:
    return content_version(row, AGENT_CONFIG_VERSION_FIELDS)


def persona_content_version(row: Any) -> str | None:
    return content_version(row, PERSONA_VERSION_FIELDS)


def memory_version(row: Any) -> str | None:
    return content_version(row, MEMORY_VERSION_FIELDS)


def page_meta(page: int, page_size: int, total: int) -> dict[str, int]:
    return {"page": page, "pageSize": page_size, "total": total}


# 概览统计的进程内状态。hub 每 5 秒轮询一次 overview()，
# DB 聚合走 15 秒 TTL 缓存，把查询压力收敛为每 15 秒一轮；
# bots/plugins/metrics 快照与 uptime 每次现算，保持实时口径。
_LOADED_AT = datetime.now(BEIJING_TZ)
_STATS_TTL_SECONDS = 15.0
_stats_state: dict[str, Any] = {"cache": None, "expires_at": 0.0, "lock": None}


def _llm_runtime_status() -> dict[str, Any]:
    """返回 WebUI 可展示的 LLM 路由状态；绝不暴露 API Key。"""

    tasks = (
        "agent_dialogue",
        "agent_proactive",
        "agent_memory",
        "agent_image",
        "agent_router",
    )
    routes: list[dict[str, Any]] = []
    missing: set[str] = set()
    for task in tasks:
        request = resolve_llm_request(task)
        decision = (
            decision_request(task)
            if task in ("agent_router", "agent_proactive")
            else None
        )
        base_url, api_key = resolve_provider(request.provider)
        configured = bool(base_url.strip() and api_key and request.model.strip())
        if not configured:
            missing.add(request.provider)
        if decision and not resolve_provider(decision.provider)[1]:
            missing.add(decision.provider)
        routes.append(
            {
                "task": task,
                "profile": request.profile,
                "api": request.api,
                "decision": {
                    "provider": decision.provider, "model": decision.model,
                    "configured": bool(resolve_provider(decision.provider)[1]),
                } if decision else None,
                "provider": request.provider,
                "model": request.model,
                "thinking": request.thinking,
                "reasoningEffort": request.reasoning_effort,
                "multimodal": request.multimodal,
                "configured": configured,
            }
        )
    return {"routes": routes, "unconfiguredProviders": sorted(missing)}


def _live_game_count(kind: str) -> dict[str, Any]:
    module = game_module(kind, "state")
    if module is None:
        return {"available": False, "count": 0}
    try:
        count = len(module.all_games())
    except Exception:  # noqa: BLE001
        count = 0
    return {"available": True, "count": count}


def _message_series(start: datetime, now: datetime):
    hour = func.substr(GroupAgentMessage.received_at.cast(String), 1, 13)
    return (
        select(hour, func.count(), func.count().filter(GroupAgentMessage.role == "bot"))
        .select_from(GroupAgentMessage)
        .where(*visible_message_clauses(now), GroupAgentMessage.received_at >= start)
        .group_by(hour)
    )


async def _db_stats(now: datetime) -> dict[str, Any]:
    """一轮 DB 聚合统计；由 ``_cached_db_stats`` 负责 TTL 缓存。"""

    cutoff_24h = now - timedelta(hours=24)
    # 北京时间当日零点；库内时间列按约定为 naive 北京时间。
    day_start = datetime(now.year, now.month, now.day)  # noqa: DTZ001
    today = now.strftime("%Y-%m-%d")
    visible = BotGroup.platform.in_(active_platforms())

    async with get_session() as session:
        activity = {
            platform: {"messages24h": total, "activeGroups24h": groups}
            for platform, total, groups in (
                await session.execute(
                    select(
                        BotGroup.platform,
                        func.count(),
                        func.count(func.distinct(GroupAgentMessage.group_id)),
                    )
                    .select_from(GroupAgentMessage)
                    .join(BotGroup, BotGroup.group_id == GroupAgentMessage.group_id)
                    .where(
                        visible,
                        *visible_message_clauses(now),
                        GroupAgentMessage.received_at >= cutoff_24h,
                    )
                    .group_by(BotGroup.platform)
                )
            ).all()
        }
        # 与工作台的小时分桶一致，每个平台至多返回 24 条无正文聚合。
        start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
        series = (await session.execute(
            _message_series(start, now)
            .add_columns(BotGroup.platform)
            .join(BotGroup, BotGroup.group_id == GroupAgentMessage.group_id)
            .where(visible)
            .group_by(BotGroup.platform)
        )).all()
        # 按平台聚合一次群配置，避免每个计数单独扫描整张表。
        config_stats = await session.execute(
            select(
                BotGroup.platform,
                func.count().filter(GroupAgentConfig.last_response_at >= cutoff_24h),
                func.sum(GroupAgentConfig.proactive_count).filter(
                    GroupAgentConfig.proactive_day == today
                ),
                func.sum(GroupAgentConfig.admin_tool_count).filter(
                    GroupAgentConfig.tool_day == today
                ),
                func.count().filter(GroupAgentConfig.memory_rebuild_required.is_(True)),
                func.count().filter(GroupAgentConfig.memory_consecutive_failures > 0),
            )
            .select_from(GroupAgentConfig)
            .join(BotGroup, BotGroup.group_id == GroupAgentConfig.group_id)
            .where(visible)
            .group_by(BotGroup.platform)
        )
        rebuild_required = failing_groups = 0
        for platform, replies, proactive, tools, rebuilds, failures in config_stats:
            activity.setdefault(
                platform, {"messages24h": 0, "activeGroups24h": 0}
            ).update(
                agentResponseGroups24h=replies,
                proactiveToday=proactive or 0,
                adminToolToday=tools or 0,
            )
            rebuild_required += rebuilds
            failing_groups += failures
        recent_error_row = (
            await session.execute(
                select(
                    GroupAgentConfig.group_id,
                    GroupAgentConfig.memory_last_error,
                    GroupAgentConfig.memory_last_attempt_at,
                )
                .join(BotGroup, BotGroup.group_id == GroupAgentConfig.group_id)
                .where(visible, GroupAgentConfig.memory_last_error.is_not(None))
                .order_by(
                    GroupAgentConfig.memory_last_attempt_at.desc().nulls_last()
                )
                .limit(1)
            )
        ).first()
        reminder_errors = int(
            await session.scalar(
                select(func.count())
                .select_from(ScheduledReminder)
                .join(BotGroup, BotGroup.group_id == ScheduledReminder.group_id)
                .where(
                    visible,
                    ScheduledReminder.enabled.is_(True),
                    ScheduledReminder.last_error.is_not(None),
                )
            )
            or 0
        )
        rpg_ended_today = await _ended_today(session, "rpg", day_start)
        werewolf_ended_today = await _ended_today(session, "werewolf", day_start)
        fanqie = await fanqie_status_counts(session)

    recent_error = None
    if recent_error_row is not None:
        group_id, error, attempted = recent_error_row
        recent_error = {"groupId": str(group_id), "error": error, "at": iso(attempted)}

    return {
        "activity": {
            **{
                key: sum(row.get(key, 0) for row in activity.values())
                for key in (
                    "messages24h",
                    "activeGroups24h",
                    "agentResponseGroups24h",
                    "proactiveToday",
                    "adminToolToday",
                )
            },
            "byPlatform": activity,
            "seriesStart": iso(start),
            "hourly": [
                {
                    "platform": platform,
                    "hour": hour_key,
                    "members": total - bots,
                    "bot": bots,
                }
                for hour_key, total, bots, platform in series
            ],
        },
        "memory": {
            "rebuildRequired": rebuild_required,
            "failingGroups": failing_groups,
            "recentError": recent_error,
        },
        "games": {
            "live": {
                "rpg": _live_game_count("rpg"),
                "werewolf": _live_game_count("werewolf"),
            },
            "endedToday": {"rpg": rpg_ended_today, "werewolf": werewolf_ended_today},
        },
        "jobs": {
            "fanqie": fanqie,
            "reminderErrors": reminder_errors,
        },
    }


async def _ended_today(
    session: AsyncSession, kind: str, day_start: datetime
) -> int | None:
    """统计今日已结束对局；子插件未加载或表不可用时返回 None 表示口径不可用。"""

    models = game_module(kind, "models")
    if models is None:
        return None
    model = models.RPGGame if kind == "rpg" else models.WerewolfGame
    ended_at = model.ended_at
    try:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(model)
                .where(ended_at.is_not(None), ended_at >= day_start)
            )
            or 0
        )
    except Exception:  # noqa: BLE001
        await session.rollback()
        return None


async def fanqie_status_counts(
    session: AsyncSession, platform: str = "all",
) -> dict[str, Any]:
    """任务概览与队列共用投递平台及状态计数。"""
    plugin = loaded_sub_plugin("fanqie")
    if plugin is None:
        return {"available": False, "byStatus": {}}
    job = plugin.models.FanqieJob
    try:
        rows = (
            await session.execute(
                select(job.status, func.count())
                .where(job.platform_scope(platform))
                .group_by(job.status)
            )
        ).all()
    except Exception:  # noqa: BLE001
        await session.rollback()
        return {"available": False, "byStatus": {}}
    return {
        "available": True,
        "byStatus": {str(status): int(count) for status, count in rows},
    }


def _stats_cache_fresh(platforms: list[str]) -> bool:
    return (
        _stats_state["cache"] is not None
        and _stats_state.get("platforms") == platforms
        and time.monotonic() < _stats_state["expires_at"]
    )


async def _cached_db_stats(now: datetime) -> dict[str, Any]:
    """带 TTL 的 DB 统计入口；并发时只放一个聚合在跑。"""

    if _stats_state["lock"] is None:
        _stats_state["lock"] = asyncio.Lock()
    lock: asyncio.Lock = _stats_state["lock"]
    platforms = active_platforms()
    if _stats_cache_fresh(platforms):
        return _stats_state["cache"]
    async with lock:
        if _stats_cache_fresh(platforms):
            return _stats_state["cache"]
        stats = await _db_stats(now)
        _stats_state["cache"] = stats
        _stats_state["platforms"] = platforms
        _stats_state["expires_at"] = time.monotonic() + _STATS_TTL_SECONDS
        return stats


def reset_stats_cache_for_tests() -> None:
    """清空概览统计缓存；只供测试隔离使用。"""

    _stats_state["cache"] = None
    _stats_state["expires_at"] = 0.0


async def overview() -> dict[str, Any]:
    platforms = active_platforms()
    async with get_session() as session:
        groups = (
            await session.execute(
                select(
                    BotGroup.platform,
                    func.count(),
                    func.count().filter(
                        agent_switches_clause(GroupAgentConfig, GroupFeature)
                    ),
                )
                .select_from(BotGroup)
                .outerjoin(
                    GroupAgentConfig, GroupAgentConfig.group_id == BotGroup.group_id
                )
                .outerjoin(
                    GroupFeature,
                    (GroupFeature.group_id == BotGroup.group_id)
                    & (GroupFeature.feature == "group_agent"),
                )
                .where(BotGroup.platform.in_(platforms))
                .group_by(BotGroup.platform)
            )
        ).all()
        user_totals = await session.execute(
            select(BotUser.platform, func.count())
            .where(BotUser.platform.in_(platforms))
            .group_by(BotUser.platform)
        )
        users = dict(user_totals.tuples().all())
        counts = {
            platform: {
                "groups": total,
                "enabledAgents": enabled,
                "users": users.pop(platform, 0),
            }
            for platform, total, enabled in groups
        }
        for platform, total in users.items():
            counts[platform] = {"groups": 0, "enabledAgents": 0, "users": total}
        # 每个平台独立取近期记录。总览不读取审计参数、操作者和执行详情。
        recent = []
        for source in platforms:
            if not counts.get(source, {}).get("groups"):
                continue
            rows = await session.execute(
                select(
                    AgentAudit.id, AgentAudit.group_id, AgentAudit.tool_name,
                    AgentAudit.result, AgentAudit.created_at, BotGroup.group_name,
                )
                .join(BotGroup, BotGroup.group_id == AgentAudit.group_id)
                .where(BotGroup.platform == source)
                .order_by(AgentAudit.created_at.desc(), AgentAudit.id.desc())
                .limit(5)
            )
            recent.extend(
                {
                    "id": str(row.id),
                    "groupId": str(row.group_id),
                    "groupName": row.group_name,
                    "platform": source,
                    "toolName": row.tool_name,
                    "result": row.result,
                    "outcome": classify_audit_result(row.result),
                    "createdAt": iso(row.created_at),
                }
                for row in rows
            )
        recent.sort(key=lambda item: (item["createdAt"], int(item["id"])), reverse=True)
    from .. import get_sub_plugin_load_report

    report = get_sub_plugin_load_report()
    plugins = [
        {"name": "Core", "state": "loaded", "detail": None},
        *[
            {
                "id": item.module_name.rsplit(".", 1)[-1],
                "name": item.label,
                "state": item.state,
                "detail": item.detail,
            }
            for item in report
        ],
    ]
    now = datetime.now(BEIJING_TZ)
    # DB 列为 naive 北京时间（见 now_beijing 约定），聚合查询必须用同口径比较。
    db_stats = await _cached_db_stats(now.replace(tzinfo=None))
    metrics_snapshot = snapshot_metrics()
    memory_stats = dict(db_stats["memory"])
    memory_stats["compactingGroups"] = compacting_group_count()
    llm_stats = _llm_runtime_status()
    return {
        "bots": [str(bot_id) for bot_id in sorted(get_bots())],
        "plugins": plugins,
        "platforms": platform_rows(get_adapters()),
        "activePlatforms": platforms,
        "platformCounts": counts,
        "counts": {
            key: sum(row[key] for row in counts.values())
            for key in ("groups", "users", "enabledAgents")
        },
        "recentAgentActions": recent,
        "metrics": metrics_snapshot,
        "stats": {
            "ai": {
                **summarize_ai_metrics(metrics_snapshot),
                "health": ai_health_snapshot(),
            },
            "llm": llm_stats,
            "activity": db_stats["activity"],
            "memory": memory_stats,
            "games": db_stats["games"],
            "jobs": db_stats["jobs"],
            "uptime": {
                "startedAt": _LOADED_AT.isoformat(),
                "uptimeSeconds": (now - _LOADED_AT).total_seconds(),
            },
        },
        "generatedAt": now.isoformat(),
    }


async def list_guest_groups(  # noqa: PLR0913 - shared directory filters
    session: AsyncSession,
    *,
    page: int,
    page_size: int,
    search: str,
    manage: bool = False,
    platform: str | None = None,
    allowed: bool | None = None,
    group_id: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """授权管理与访客目录共用分页。访客只连接授权群，不读取 Agent 设置。"""
    stmt = guest_groups_query(manage=manage)
    members = (
        select(func.count()).select_from(UserGroup)
        .where(UserGroup.group_id == BotGroup.group_id).scalar_subquery()
    )
    if platform:
        stmt = stmt.where(BotGroup.platform == platform)
    if group_id is not None:
        stmt = stmt.where(BotGroup.group_id == group_id)
    if allowed is not None:
        grant = GuestGroupAccess.group_id.is_not(None)
        stmt = stmt.where(grant if allowed else ~grant)
    match = search_clause(search, BotGroup.group_name, BotGroup.group_id)
    if match is not None:
        stmt = stmt.where(match)
    total = int(await session.scalar(stmt.with_only_columns(func.count())) or 0)
    stmt = stmt.add_columns(members).order_by(
        BotGroup.last_active_at.desc(), BotGroup.group_id
    )
    rows = await session.execute(stmt.offset((page - 1) * page_size).limit(page_size))
    items = []
    for row, allowed_id, member_count in rows:
        item = {
            "groupId": str(row.group_id),
            "groupName": row.group_name,
            "memberCount": member_count,
        }
        if manage:
            item.update(
                platform=row.platform,
                lastActiveAt=iso(row.last_active_at),
                guestAllowed=allowed_id is not None,
            )
        items.append(item)
    return items, total


async def get_group(session: AsyncSession, group_id: int) -> dict[str, Any]:
    row = await require_group(session, group_id)
    member_count = int(
        await session.scalar(
            select(func.count())
            .select_from(UserGroup)
            .where(UserGroup.group_id == group_id)
        )
        or 0
    )
    return {
        "groupId": str(row.group_id),
        "platform": row.platform,
        "groupName": row.group_name,
        "firstSeenAt": iso(row.first_seen_at),
        "lastActiveAt": iso(row.last_active_at),
        "memberCount": member_count,
        "features": await group_feature_rows(session, group_id, platform=row.platform),
    }


async def group_feature_rows(
    session: AsyncSession, group_id: int, *, platform: str | None = None
) -> list[dict[str, Any]]:
    if platform is None:
        platform = (await require_group(session, group_id)).platform
    overrides = {
        row.feature: row
        for row in (
            await session.execute(
                select(GroupFeature).where(GroupFeature.group_id == group_id)
            )
        )
        .scalars()
        .all()
    }
    agent_config = await session.get(GroupAgentConfig, group_id)
    result: list[dict[str, Any]] = []
    for key, name in managed_features(platform).items():
        override = overrides[key].enabled if key in overrides else None
        effective = override if override is not None else True
        source = "group" if key in overrides else "default"
        if key == "group_agent":
            effective = agent_switches_on(platform, agent_config, feature=override)
            if (
                agent_config is not None
                and not agent_config.enabled
                and override is not False
            ):
                override = False
                source = "agent_config"
        result.append(
            {
                "key": key,
                "name": name,
                "override": override,
                "inherited": key != "group_agent" or platform == Platform.QQ,
                "effective": bool(effective),
                "source": source,
            }
        )
    return result


async def user_feature_rows(
    session: AsyncSession, user_id: int, group_id: int | None
) -> list[dict[str, Any]]:
    if group_id is None:
        user = await require_user(session, user_id)
        overrides = {
            row.feature: row
            for row in (
                await session.execute(
                    select(GlobalUserFeature).where(
                        GlobalUserFeature.user_id == user_id
                    )
                )
            )
            .scalars()
            .all()
        }
        return [
            {
                "key": key,
                "name": name,
                "override": overrides[key].enabled if key in overrides else None,
                "inherited": True,
                "effective": overrides[key].enabled if key in overrides else True,
                "source": "global_user" if key in overrides else "default",
            }
            for key, name in managed_features(user.platform, private=True).items()
        ]
    group_overrides = {
        row.feature: row
        for row in (
            await session.execute(
                select(GroupFeature).where(GroupFeature.group_id == group_id)
            )
        )
        .scalars()
        .all()
    }
    overrides = {
        row.feature: row
        for row in (
            await session.execute(
                select(UserFeature).where(
                    UserFeature.group_id == group_id, UserFeature.user_id == user_id
                )
            )
        )
        .scalars()
        .all()
    }
    agent_config = await session.get(GroupAgentConfig, group_id)
    group = await require_group(session, group_id)
    agent_override = group_overrides.get("group_agent")
    group_agent_master = agent_switches_on(
        group.platform,
        agent_config,
        feature=agent_override.enabled if agent_override else None,
    )
    result = []
    for key, name in managed_features(group.platform).items():
        user_row = overrides.get(key)
        group_row = group_overrides.get(key)
        effective = (
            user_row.enabled if user_row else group_row.enabled if group_row else True
        )
        source = "user" if user_row else "group" if group_row else "default"
        if key == "group_agent" and not group_agent_master:
            # 群级总开关是硬门禁；成员显式开启只能在群级允许时生效。
            effective = False
            source = "group"
        result.append(
            {
                "key": key,
                "name": name,
                "override": user_row.enabled if user_row else None,
                "inherited": group_agent_master
                if key == "group_agent"
                else group_row.enabled
                if group_row
                else True,
                "effective": effective,
                "source": source,
            }
        )
    return result


async def set_group_feature(
    session: AsyncSession, group_id: int, feature: str, override: bool | None
) -> None:
    if feature == "group_agent":
        if override is not None:
            if (
                await set_agent_runtime_enabled(session, group_id, enabled=override)
                is None
            ):
                raise HTTPException(503, "Agent 配置暂时不可用")
            return
        # 继承时清掉专用禁用状态。此后 QQ 默认开，Telegram 缺少显式授权时关。
        config = await get_or_create_config(session, group_id)
        if config is None:
            raise HTTPException(503, "Agent 配置暂时不可用")
        config.enabled = True
    row = await session.get(GroupFeature, {"group_id": group_id, "feature": feature})
    if override is None:
        if row is not None:
            await session.delete(row)
        return
    if row is None:
        session.add(GroupFeature(group_id=group_id, feature=feature, enabled=override))
    else:
        row.enabled = override


async def set_user_feature(
    session: AsyncSession,
    user_id: int,
    feature: str,
    override: bool | None,
    *,
    group_id: int | None,
) -> None:
    if group_id is None:
        row = await session.get(
            GlobalUserFeature, {"user_id": user_id, "feature": feature}
        )
        if override is None:
            if row is not None:
                await session.delete(row)
        elif row is None:
            session.add(
                GlobalUserFeature(user_id=user_id, feature=feature, enabled=override)
            )
        else:
            row.enabled = override
        return
    row = await session.get(
        UserFeature, {"group_id": group_id, "user_id": user_id, "feature": feature}
    )
    if override is None:
        if row is not None:
            await session.delete(row)
    elif row is None:
        session.add(
            UserFeature(
                group_id=group_id, user_id=user_id, feature=feature, enabled=override
            )
        )
    else:
        row.enabled = override


def serialize_agent_config(
    row: GroupAgentConfig | None, group_id: int
) -> dict[str, Any]:
    if row is None:
        # SQLAlchemy column defaults are applied on INSERT, not on plain construction.
        # Return the real runtime defaults for a group that has no persisted config yet.
        return {
            "groupId": str(group_id),
            "enabled": True,
            "replyTriggerEnabled": True,
            "explicitWakeupEnabled": True,
            "proactiveEnabled": True,
            "proactiveProbability": 0.35,
            "proactiveActiveEnabled": True,
            "shortConversationEnabled": True,
            "proactiveActiveProbability": 0.25,
            "proactiveActiveWindowMinutes": 12,
            "idleThresholdMinutes": 15,
            "cooldownMinutes": 8,
            "dailyLimit": 30,
            "rawRetentionDays": 7,
            "crossGroupVisibility": "public_summary",
            "mediaCacheEnabled": False,
            "adminToolDailyLimit": 30,
            "criticalToolDailyLimit": 5,
            "toolAllowlist": default_tool_allowlist(),
            "proactiveToday": 0,
            "adminToolsToday": 0,
            "criticalToolsToday": 0,
            "version": None,
        }
    return {
        "groupId": str(group_id),
        "enabled": row.enabled,
        "replyTriggerEnabled": row.reply_trigger_enabled,
        "explicitWakeupEnabled": row.explicit_wakeup_enabled,
        "proactiveEnabled": row.proactive_enabled,
        "proactiveProbability": row.proactive_probability,
        "proactiveActiveEnabled": row.proactive_active_enabled,
        "shortConversationEnabled": row.short_conversation_enabled,
        "proactiveActiveProbability": row.proactive_active_probability,
        "proactiveActiveWindowMinutes": row.proactive_active_window_minutes,
        "idleThresholdMinutes": row.idle_threshold_minutes,
        "cooldownMinutes": row.cooldown_minutes,
        "dailyLimit": row.daily_limit,
        "rawRetentionDays": row.raw_retention_days,
        "crossGroupVisibility": row.cross_group_visibility,
        "mediaCacheEnabled": row.media_cache_enabled,
        "adminToolDailyLimit": row.admin_tool_daily_limit,
        "criticalToolDailyLimit": row.critical_tool_daily_limit,
        "toolAllowlist": list(row.tool_allowlist or []),
        "proactiveToday": row.proactive_count,
        "adminToolsToday": row.admin_tool_count,
        "criticalToolsToday": row.critical_tool_count,
        "version": agent_config_version(row),
    }


def serialize_persona(row: GroupAgentConfig | None, group_id: int) -> dict[str, Any]:
    """人设页数据：本群卡（可继续编辑的草稿）+ 实际生效的卡与来源。"""

    card = group_persona_card(row)
    effective = resolve_persona_source(row)
    resolved = resolve_persona(row)
    global_resolved = global_persona()
    return {
        "groupId": str(group_id),
        "enabled": row.persona_enabled if row else False,
        "schemaVersion": PERSONA_SCHEMA_VERSION,
        "card": card.api_dict(),
        "effectiveCard": effective.card.api_dict(),
        "source": effective.source,
        "sourceLabel": persona_source_label(effective),
        "globalCard": global_resolved.card.api_dict(),
        "globalLabel": persona_source_label(global_resolved),
        "globalSummary": persona_card_summary(global_resolved.card),
        "presets": persona_preset_payloads(),
        "summary": persona_summary(row),
        "behavior": persona_behavior(row).as_dict(),
        # 情绪表达强度跟随实际生效的人设，跟随全局时不读本群暂存草稿。
        "emotion": emotion_public_state(
            row.emotion_state if row and isinstance(row.emotion_state, dict) else {},
            expressiveness=effective.card.expressiveness,
        ),
        "compiled": prompt_persona(resolved),
        "promptTokens": persona_prompt_tokens(resolved),
        "promptTokenLimit": PERSONA_PROMPT_TOKEN_LIMIT,
        "trimmed": bool(resolved.get("trimmed")),
        "trimmedFields": resolved["trimmed_fields"],
        "version": persona_content_version(row),
    }


def serialize_memory(row: AgentMemory) -> dict[str, Any]:
    """Administrator projection with full memory provenance/governance fields."""

    return {
        "id": str(row.id),
        "groupId": str(row.group_id) if row.group_id is not None else None,
        "subjectUserId": str(row.subject_user_id)
        if int(row.subject_user_id or 0) != 0
        else None,
        "scope": row.scope,
        "type": row.memory_type,
        "key": row.memory_key,
        "content": row.content,
        "sourceKind": row.source_kind,
        "evidenceMessageIds": [
            str(value) for value in row.evidence_message_ids or []
        ],
        "provenance": {
            "kind": row.source_kind,
            "evidenceCount": len(row.evidence_message_ids or []),
            "firstObservedAt": iso(row.created_at),
            "lastConfirmedAt": iso(row.updated_at),
        },
        "relatedUserIds": [str(value) for value in row.related_user_ids or []],
        "salience": row.salience,
        "confidence": row.confidence,
        "visibility": row.visibility,
        "createdAt": iso(row.created_at),
        "updatedAt": iso(row.updated_at),
        "expiresAt": iso(row.expires_at),
        "accessCount": int(getattr(row, "access_count", 0) or 0),
        "lastAccessedAt": iso(getattr(row, "last_accessed_at", None)),
        "version": memory_version(row),
    }


def serialize_guest_memory(row: AgentMemory) -> dict[str, Any]:
    """Minimal human-readable memory projection for guest viewers.

    Resource identity and the subject are retained so the read-only UI can group
    and render memories, while evidence ids, provenance, source/debug metadata,
    related-user internals and governance fields stay administrator-only.
    """

    return {
        "id": str(row.id),
        "subjectUserId": str(row.subject_user_id)
        if int(row.subject_user_id or 0) != 0
        else None,
        "type": row.memory_type,
        "key": row.memory_key,
        "content": row.content,
        "confidence": row.confidence,
        "updatedAt": iso(row.updated_at),
    }


def serialize_relation(row: AgentRelation) -> dict[str, Any]:
    """Administrator projection with relation evidence/source metadata."""

    return {
        "id": str(row.id),
        "groupId": str(row.group_id),
        "subjectUserId": str(row.subject_user_id),
        "objectUserId": str(row.object_user_id),
        "type": row.relation_type,
        "sourceKind": row.source_kind,
        "note": row.note,
        "confidence": row.confidence,
        "evidenceCount": row.evidence_count,
        "lastSeenAt": iso(row.last_seen_at),
    }


def serialize_guest_relation(row: AgentRelation) -> dict[str, Any]:
    """Minimal relation projection for guest viewers."""

    return {
        "id": str(row.id),
        "subjectUserId": str(row.subject_user_id),
        "objectUserId": str(row.object_user_id),
        "type": row.relation_type,
        "note": row.note,
        "confidence": row.confidence,
        "lastSeenAt": iso(row.last_seen_at),
    }


# 图谱端点与导出端点同口径：全量边上限 5000，超出时以 meta.truncated 告知前端。
RELATION_GRAPH_LIMIT = 5000


async def _group_story(
    session: AsyncSession,
    scope: GroupVisibility,
    *,
    active: dict[int, str],
) -> dict[str, Any]:
    """仅投影真实的 Bot 来往，访客永远不加载摘要、个人资料和经历原文。"""
    now = datetime.now(BEIJING_TZ).replace(tzinfo=None)
    group_id, guest, receiver = scope.group_id, scope.guest, scope.receiver
    users = set(active) - scope.opted_out
    if group_id < 0:
        if receiver is None:
            return {}
        users &= scope.members
    bonds = await prefetch_bonds(
        session, group_id, user_ids=users, bot_id=receiver.bot_id if receiver else None
    )
    story: dict[str, Any] = {}
    if bonds:
        config = await session.get(GroupAgentConfig, group_id)
        persona = effective_persona_card(config).name or "Bot"
        positions = await group_positions(
            session, {group_id}, now=now, allowed_members=users
        )
        bots: dict[int, dict[str, Any]] = {}
        for (bot, user), row in sorted(bonds.items()):
            if bot == user or bot in scope.opted_out:
                continue
            data = bond_summary(row, now)
            if bot not in bots:
                bots[bot] = {
                    "name": persona,
                    "place": positions.get((group_id, bot), ""),
                    "contacts": [],
                    **({} if guest else {"botId": str(bot)}),
                }
            bots[bot]["contacts"].append(
                {
                    "userId": str(user),
                    "name": active[user],
                    "stage": data["stage"],
                    "stageLabel": data["stage_label"],
                    "label": data["label"],
                    "lastInteractionAt": iso(row.last_interaction_at),
                }
            )
        story["agents"] = list(bots.values())
    if not guest and (background := await _group_background(session, scope, now)):
        story["background"] = background
    return story


async def _group_background(
    session: AsyncSession, scope: GroupVisibility, now: datetime
) -> dict[str, Any] | None:
    receiver = scope.receiver
    if receiver:
        summaries = [
            *receiver.summary_clauses,
            AgentMemory.memory_key.startswith("tg_daily:", autoescape=True),
            AgentMemory.expires_at >= now,
        ]
    else:
        summaries = [
            *scope.memories(),
            AgentMemory.memory_type == "summary",
            AgentMemory.visibility == "group",
            AgentMemory.subject_user_id == 0,
            ~AgentMemory.memory_key.startswith("public_daily:"),
        ]
    rows = await session.scalars(
        select(AgentMemory)
        .where(*summaries)
        .order_by(AgentMemory.updated_at.desc(), AgentMemory.id.desc())
        .limit(6)
    )
    for summary in rows:
        if receiver and not summary_visible_to_group(summary, scope.members):
            continue
        if not reject_reason(summary.content):
            return {
                "text": summary.content[:360],
                "updatedAt": iso(summary.updated_at),
            }
    return None


async def load_relation_graph(
    session: AsyncSession, group_id: int, *, guest: bool = False
) -> dict[str, Any]:
    """关系图谱数据。

    管理员保留全群成员节点以支持治理视图；访客仅返回实际出现在可展示
    关系边中的节点，避免通过孤立节点泄露 opted-out 或无关群成员。
    """

    scope = await group_visibility(session, group_id, guest=guest)
    opted_out = scope.opted_out
    relation_rows = list(
        (
            await session.execute(
                select(AgentRelation)
                .where(*scope.relations())
                .order_by(AgentRelation.id)
                .limit(RELATION_GRAPH_LIMIT + 1)
            )
        )
        .scalars()
        .all()
    )
    relation_truncated = len(relation_rows) > RELATION_GRAPH_LIMIT
    if relation_truncated:
        relation_rows = relation_rows[:RELATION_GRAPH_LIMIT]

    degrees: dict[int, int] = {}
    for row in relation_rows:
        degrees[int(row.subject_user_id)] = (
            degrees.get(int(row.subject_user_id), 0) + 1
        )
        degrees[int(row.object_user_id)] = degrees.get(int(row.object_user_id), 0) + 1

    member_rows = list(
        (
            await session.execute(
                select(UserGroup, BotUser)
                .join(BotUser, BotUser.user_id == UserGroup.user_id)
                .where(UserGroup.group_id == group_id)
                .order_by(UserGroup.user_id)
                .limit(RELATION_GRAPH_LIMIT + 1)
            )
        )
        .all()
    )
    member_truncated = len(member_rows) > RELATION_GRAPH_LIMIT
    if member_truncated:
        member_rows = member_rows[:RELATION_GRAPH_LIMIT]

    nodes: dict[int, dict[str, Any]] = {}
    active = {
        int(user.user_id): (
            membership.group_nickname or user.nickname or str(user.user_id)
        )
        for membership, user in member_rows
        if membership.is_active
    }
    for membership, user in member_rows:
        user_id = int(user.user_id)
        if user_id in opted_out:
            continue
        if guest and user_id not in degrees:
            continue
        nodes[user_id] = {
            "userId": str(user.user_id),
            "nickname": user.nickname,
            "groupNickname": membership.group_nickname,
            "role": membership.role,
            "linked": user_id in degrees,
            "degree": degrees.get(user_id, 0),
        }
    # 关系端点可能已不在成员表（退群残留），补齐为昵称回退节点，避免边悬空。
    for user_id, degree in degrees.items():
        if user_id not in nodes:
            nodes[user_id] = {
                "userId": str(user_id),
                "nickname": "",
                "groupNickname": None,
                "role": "member",
                "linked": True,
                "degree": degree,
            }

    relation_serializer = serialize_guest_relation if guest else serialize_relation
    meta = {"relationTruncated": relation_truncated}
    if not guest:
        # 这是管理员治理视图的成员表截断信息；访客没有必要知道群成员表规模。
        meta["memberTruncated"] = member_truncated
    return {
        **await _group_story(session, scope, active=active),
        "nodes": [nodes[key] for key in sorted(nodes)],
        "edges": [relation_serializer(row) for row in relation_rows],
        "meta": meta,
    }


def serialize_agent_message(row: GroupAgentMessage) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "messageId": str(row.message_id),
        "groupId": str(row.group_id),
        "userId": str(row.user_id),
        "senderName": row.sender_name,
        "role": row.role,
        "title": row.title,
        "text": row.normalized_text,
        "receivedAt": iso(row.received_at),
        "expiresAt": iso(row.expires_at),
    }


async def agent_memory_status(
    session: AsyncSession, group_id: int, *, platform: str
) -> dict[str, Any]:
    """记忆治理状态：未整理消息量、整理游标与按类型的记忆计数。"""

    now = datetime.now(BEIJING_TZ).replace(tzinfo=None)
    config = await session.get(GroupAgentConfig, group_id)
    runtime_enabled = await agent_runtime_enabled(
        session, group_id, config=config, platform=platform
    )
    cursor = int(config.last_compacted_message_id or 0) if config else 0
    # 与整理取数口径一致：过期但未整理的消息仍算待整理（purge 会保留
    # 到硬上限），状态页不得把它们显示成"已无积压"。
    pending_clauses = [
        GroupAgentMessage.group_id == group_id,
        GroupAgentMessage.id > cursor,
    ]
    pending = int(
        await session.scalar(
            select(func.count()).select_from(GroupAgentMessage).where(*pending_clauses)
        )
        or 0
    )
    last_compacted_at = None
    if cursor > 0:
        last_compacted_at = await session.scalar(
            select(GroupAgentMessage.received_at).where(GroupAgentMessage.id == cursor)
        )
    scope = await group_visibility(session, group_id)
    memory_clauses = scope.memories()
    type_rows = (
        await session.execute(
            select(AgentMemory.memory_type, func.count())
            .where(*memory_clauses)
            .group_by(AgentMemory.memory_type)
        )
    ).all()
    counts_by_type = {str(row[0]): int(row[1] or 0) for row in type_rows}
    source_rows = (
        await session.execute(
            select(AgentMemory.source_kind, func.count())
            .where(*memory_clauses)
            .group_by(AgentMemory.source_kind)
        )
    ).all()
    # COUNT(CASE ...) 只统计条件成立的行，空集合为 0。
    access_total, accessed_rows, expiring_soon, weekly, oldest, newest = (
        await session.execute(
            select(
                func.sum(AgentMemory.access_count),
                func.count(case((AgentMemory.access_count > 0, 1))),
                func.count(case((AgentMemory.expires_at < now + timedelta(days=7), 1))),
                func.count(case((AgentMemory.memory_key.startswith("weekly:"), 1))),
                func.min(AgentMemory.updated_at),
                func.max(AgentMemory.updated_at),
            ).where(*memory_clauses)
        )
    ).one()
    return {
        "countsBySource": {str(row[0]): int(row[1] or 0) for row in source_rows},
        "accessTotal": int(access_total or 0),
        "accessedMemories": int(accessed_rows or 0),
        "expiringWithin7Days": int(expiring_soon or 0),
        "weeklySummaries": int(weekly or 0),
        "pendingAccessFlush": pending_access_count(),
        "groupId": str(group_id),
        "runtimeEnabled": runtime_enabled,
        "pendingMessages": pending,
        "lastCompactedMessageId": cursor or None,
        "lastCompactedAt": iso(last_compacted_at),
        "countsByType": counts_by_type,
        "total": sum(counts_by_type.values()),
        "oldestUpdatedAt": iso(oldest),
        "newestUpdatedAt": iso(newest),
        "rebuildRequired": bool(config and config.memory_rebuild_required),
        "lastAttemptAt": iso(config.memory_last_attempt_at if config else None),
        "lastSuccessAt": iso(config.memory_last_success_at if config else None),
        "lastError": config.memory_last_error if config else None,
        "consecutiveFailures": int(
            config.memory_consecutive_failures if config else 0
        ),
        "inFlight": bool(runtime_enabled and is_memory_compacting(group_id)),
    }


TELEGRAM_MEMORY_GRANTS = (
    "get_person_profile",
    "get_my_relationship",
    "forget_about_me",
)


def telegram_agent_limits() -> dict[str, Any]:
    from ..yawn_agent.telegram_group_manage import MODEL_COMMANDS
    from ..yawn_agent.telegram_group_proactive import DAILY_CAP, MIN_GAP

    return {
        "maxDaily": DAILY_CAP,
        "minCooldown": int(MIN_GAP.total_seconds() / 60),
        "privilegedTools": [*MODEL_COMMANDS, "send_file", *TELEGRAM_MEMORY_GRANTS],
    }


async def agent_diagnostics(  # noqa: C901,PLR0912,PLR0915
    session: AsyncSession, group_id: int, *, group: BotGroup | None = None
) -> dict[str, Any]:
    """聚合群 Agent 当前运行门槛、LLM 路由和记忆治理状态。"""

    config = await session.get(GroupAgentConfig, group_id)
    platform = group.platform if group else Platform.QQ
    native = (
        await telegram_group_status(session, group.platform_id)
        if group and platform == Platform.TELEGRAM else None
    )
    bot_ids = (
        native["receivers"]
        if native
        else sorted(get_bots())
        if platform == Platform.QQ
        else []
    )
    enabled = await agent_runtime_enabled(
        session, group_id, config=config, platform=platform
    )
    reply_trigger_enabled = bool(config.reply_trigger_enabled) if config else True
    explicit_wakeup_enabled = bool(config.explicit_wakeup_enabled) if config else True
    proactive_configured = bool(config.proactive_enabled) if config else True
    proactive_active_configured = (
        bool(config.proactive_active_enabled) if config else True
    )
    short_conversation_configured = (
        bool(config.short_conversation_enabled) if config else True
    )
    daily_limit = int(config.daily_limit) if config else 30
    cooldown_minutes = int(config.cooldown_minutes) if config else 8
    pipeline = agent_pipeline_constants()
    limits = telegram_agent_limits() if native is not None else None
    if native is not None and limits is not None:
        from ..yawn_agent.telegram_group_proactive import followup_limit

        daily_limit = min(daily_limit, limits["maxDaily"])
        cooldown_minutes = max(cooldown_minutes, limits["minCooldown"])
        pipeline["conversationMaxBotTurns"] = followup_limit(config)
        proactive_active_configured &= native["interjection"]
        short_conversation_configured &= (
            native["shortConversation"]
            and proactive_configured
            and pipeline["conversationMaxBotTurns"] > 1
        )
    proactive_active_enabled = bool(
        enabled and proactive_configured and proactive_active_configured
    )
    short_conversation_enabled = bool(enabled and short_conversation_configured)
    last_agent_at = config.last_agent_at if config else None
    last_proactive_at = config.last_proactive_at if config else None
    active_topic = config.active_topic if config else None
    media_cache_enabled = bool(
        config and config.media_cache_enabled and platform == Platform.QQ
    )
    now = datetime.now(BEIJING_TZ).replace(tzinfo=None)
    today = now.strftime("%Y-%m-%d")
    proactive_today = (
        int(config.proactive_count)
        if config is not None and config.proactive_day == today
        else 0
    )
    cooldown_remaining = 0
    if last_proactive_at is not None and cooldown_minutes > 0:
        elapsed = max((now - last_proactive_at).total_seconds() / 60.0, 0.0)
        cooldown_remaining = max(0, math.ceil(float(cooldown_minutes) - elapsed))

    conversation = None
    for bot_id in bot_ids:
        try:
            current = current_conversation(int(bot_id), group_id)
        except (TypeError, ValueError):
            current = None
        if current is not None and short_conversation_enabled:
            conversation = {
                "enabled": short_conversation_enabled,
                "active": True,
                "sessionId": current.session_id,
                "topic": current.topic,
                "botTurns": current.bot_turns,
                "evaluations": current.evaluation_count,
                "consecutiveWaits": current.consecutive_waits,
            }
            break
    if conversation is None:
        conversation = {
            "enabled": short_conversation_enabled,
            "active": False,
            "sessionId": None,
            "topic": None,
            "botTurns": 0,
            "evaluations": 0,
            "consecutiveWaits": 0,
        }

    warmup = (
        await _warmup_diagnostics(session, group_id, config, now)
        if platform == Platform.QQ
        else None
    )
    memory = await agent_memory_status(session, group_id, platform=platform)
    llm = _llm_runtime_status()
    route_by_task = {item["task"]: item for item in llm["routes"]}
    blockers: list[dict[str, str]] = []
    if not enabled:
        blockers.append(
            {
                "code": "agent_disabled",
                "severity": "error",
                "title": "Agent 已关闭",
                "detail": (
                    "群级总开关关闭时不会响应、主动发言或短会话续聊，"
                    "也不会自动采集和整理记忆。"
                ),
            }
        )
    if enabled and native and native["online"] and not bot_ids:
        blockers.append(
            {
                "code": "native_group_unavailable",
                "severity": "error",
                "title": "尚未建立 Bot 账号映射"
                if native["authorized"]
                else "Telegram 群尚未获得对话授权",
                "detail": "检查对话开关、采集范围、隐私模式、管理员身份与账号映射。",
            }
        )
    elif enabled and not bot_ids:
        blockers.append(
            {
                "code": "bot_offline",
                "severity": "error",
                "title": "Bot 当前离线",
                "detail": "没有已连接的 Bot 账号，群 Agent 无法收发消息。",
            }
        )
    if enabled and not route_by_task["agent_dialogue"]["configured"]:
        blockers.append(
            {
                "code": "dialogue_llm_unconfigured",
                "severity": "error",
                "title": "对话 LLM 路由不可用",
                "detail": "Agent 对话任务所选 Provider 缺少可用密钥或模型。",
            }
        )
    proactive_enabled = bool(enabled and proactive_configured)
    if enabled and not proactive_enabled:
        blockers.append(
            {
                "code": "proactive_disabled",
                "severity": "info",
                "title": "主动参与已关闭",
                "detail": (
                    "Agent 仍会响应明确呼叫，但不会自行暖场或加入正在进行的聊天。"
                ),
            }
        )
    if proactive_enabled and proactive_today >= daily_limit:
        blockers.append(
            {
                "code": "proactive_daily_limit",
                "severity": "warning",
                "title": "今日主动发言额度已用尽",
                "detail": f"今日已用 {proactive_today}/{daily_limit} 次。",
            }
        )
    elif proactive_enabled and warmup is not None and warmup["paused"]:
        blockers.append(
            {
                "code": "warmup_paused",
                "severity": "info",
                "title": "冷场暖场已暂停",
                "detail": str(warmup["gate"]["reason"]),
            }
        )
    elif proactive_enabled and cooldown_remaining > 0:
        blockers.append(
            {
                "code": "proactive_cooldown",
                "severity": "info",
                "title": "主动发言仍在冷却",
                "detail": f"预计还需约 {cooldown_remaining} 分钟才满足主动冷却门槛。",
            }
        )
    if enabled and (
        proactive_enabled or short_conversation_enabled
    ) and not route_by_task["agent_proactive"]["configured"]:
        blockers.append(
            {
                "code": "proactive_llm_unconfigured",
                "severity": "error",
                "title": "主动/短会话 LLM 路由不可用",
                "detail": "主动发言与短会话续聊任务所选 Provider 缺少可用密钥或模型。",
            }
        )
    if memory["rebuildRequired"]:
        blockers.append(
            {
                "code": "memory_rebuild_required",
                "severity": "warning",
                "title": "记忆需要重建",
                "detail": (
                    "当前记忆状态被标记为需要重建，建议先完成重建再观察对话质量。"
                ),
            }
        )
    if int(memory["consecutiveFailures"]) > 0:
        blockers.append(
            {
                "code": "memory_failures",
                "severity": "warning",
                "title": "记忆整理最近连续失败",
                "detail": str(memory["lastError"] or "记忆整理失败，未记录具体错误。"),
            }
        )

    # 旧测试与历史行可能缺少配额列，按运行时默认值兜底。
    tool_same_day = getattr(config, "tool_day", None) == today
    tools = {
        "adminToday": (
            int(getattr(config, "admin_tool_count", 0) or 0) if tool_same_day else 0
        ),
        "adminLimit": int(getattr(config, "admin_tool_daily_limit", 30) or 30),
        "criticalToday": (
            int(getattr(config, "critical_tool_count", 0) or 0)
            if tool_same_day
            else 0
        ),
        "criticalLimit": int(getattr(config, "critical_tool_daily_limit", 5) or 5),
        "allowlist": (
            list(getattr(config, "tool_allowlist", None) or [])
            if config is not None
            else default_tool_allowlist()
        ),
    }

    if limits:
        tools["allowlist"] = [
            key for key in tools["allowlist"] if key in limits["privilegedTools"]
        ]
    return {
        "groupId": str(group_id),
        "tools": tools,
        "platform": platform,
        "pipeline": pipeline,
        "effective": {
            "enabled": enabled,
            "replyTriggerEnabled": bool(enabled and reply_trigger_enabled),
            "explicitWakeupEnabled": bool(enabled and explicit_wakeup_enabled),
            "proactiveEnabled": proactive_enabled,
            "proactiveActiveEnabled": proactive_active_enabled,
            "proactiveToday": proactive_today,
            "dailyLimit": daily_limit,
            "dailyRemaining": max(daily_limit - proactive_today, 0),
            "cooldownMinutes": cooldown_minutes,
            "cooldownRemainingMinutes": cooldown_remaining,
            "lastAgentAt": iso(last_agent_at),
            "lastProactiveAt": iso(last_proactive_at),
            "activeTopic": active_topic,
            "mediaCacheEnabled": media_cache_enabled,
            "idleThresholdMinutes": int(
                getattr(config, "idle_threshold_minutes", 15) or 15
            ),
            "proactiveProbability": float(
                getattr(config, "proactive_probability", 0.35) or 0
            ),
            "proactiveActiveProbability": float(
                getattr(config, "proactive_active_probability", 0.25) or 0
            ),
            "proactiveActiveWindowMinutes": int(
                getattr(config, "proactive_active_window_minutes", 12) or 12
            ),
            "shortConversation": conversation,
            "warmup": warmup,
        },
        "memory": memory,
        "llm": llm,
        "persona": _diagnostic_persona(config),
        "blockers": blockers,
        "generatedAt": datetime.now(BEIJING_TZ).isoformat(),
    }


def _diagnostic_persona(config: GroupAgentConfig | None) -> dict[str, Any]:
    """诊断报告里的人设来源：本群自定义 / 人设库全局人设（带名字）/ 内置默认。"""

    resolved = resolve_persona_source(config)
    return {
        "source": resolved.source,
        "sourceLabel": persona_source_label(resolved),
        "summary": persona_card_summary(resolved.card),
    }


# 这些门槛只有等真人开口才会解除；其余（退避、深夜）到点自动恢复。
_WARMUP_PAUSE_CODES = frozenset({"unanswered_cap", "closed", "dead_group", "no_human"})


async def _warmup_diagnostics(
    session: AsyncSession,
    group_id: int,
    config: GroupAgentConfig | None,
    now: datetime,
) -> dict[str, Any] | None:
    """当前这段冷场的暖场事实与门槛结论；与调度器用同一套判定。"""

    if config is None:
        return None
    try:
        state = await _warmup_state(session, group_id, now)
    except Exception:  # noqa: BLE001
        # 诊断是尽力而为；旧库缺表等情况不能拖垮整页。
        return None
    gate = _idle_warmup.evaluate_warmup_gate(
        config, state, now, behavior=persona_behavior(config)
    )
    return {
        **state.as_dict(),
        "gate": gate.as_dict(),
        "paused": gate.code in _WARMUP_PAUSE_CODES,
        "dailyCap": _idle_warmup.warmup_daily_cap(config),
    }


def agent_pipeline_constants() -> dict[str, Any]:
    """群对话管线的固定节奏参数（代码常量，只读展示给管理员）。"""

    return {
        "callContinuationSeconds": _turn_intake.CALL_CONTINUATION_SECONDS,
        "coalesceWindowSeconds": _turn_intake.COALESCE_WINDOW_SECONDS,
        "maxCoalescedMessages": _turn_intake.MAX_COALESCED_MESSAGES,
        "conversationDirectQuietSeconds": (
            _conversation_runtime.CONVERSATION_DIRECT_QUIET_SECONDS
        ),
        "conversationQuietSeconds": _conversation_runtime.CONVERSATION_QUIET_SECONDS,
        "conversationMaxSeconds": _conversation_runtime.CONVERSATION_MAX_SECONDS,
        "conversationMaxBotTurns": _conversation_runtime.CONVERSATION_MAX_BOT_TURNS,
        "warmupMaxUnanswered": _idle_warmup.WARMUP_MAX_UNANSWERED,
        "warmupBackoffFactor": _idle_warmup.WARMUP_BACKOFF_FACTOR,
        "warmupDailyCap": _idle_warmup.WARMUP_DAILY_CAP,
        "warmupDeadGroupHours": _idle_warmup.WARMUP_DEAD_GROUP_HOURS,
        "warmupQuietHours": list(_idle_warmup.WARMUP_QUIET_HOURS),
        "warmupMinIdleMinutes": _idle_warmup.WARMUP_MIN_IDLE_MINUTES,
    }


AGENT_ACTIVITY_TOP_MEMBERS = 5


async def agent_activity(
    session: AsyncSession, group_id: int, *, now: datetime, hours: int = 24
) -> dict[str, Any]:
    """按小时聚合最近 N 小时群消息与 Bot 回复，供 Agent 工作台画活跃曲线。"""

    end_hour = now.replace(minute=0, second=0, microsecond=0)
    start = end_hour - timedelta(hours=hours - 1)
    target = GroupAgentMessage.group_id == group_id
    series = {
        hour: (total - bot, bot)
        for hour, total, bot in await session.execute(
            _message_series(start, now).where(target)
        )
    }
    buckets = []
    for index in range(hours):
        at = start + timedelta(hours=index)
        members, bots = series.get(at.strftime("%Y-%m-%d %H"), (0, 0))
        buckets.append({"hour": iso(at), "members": members, "bot": bots})

    # 排行仅取前五名及其最近一次可见的群昵称，不把整周聊天逐条读回。
    ranking = (
        select(
            GroupAgentMessage.user_id,
            func.count().label("messages"),
            func.count().over().label("active"),
            func.max(GroupAgentMessage.id)
            .filter(GroupAgentMessage.sender_name != "")
            .label("last_named"),
        )
        .where(
            *visible_message_clauses(now),
            target,
            GroupAgentMessage.received_at >= start,
            GroupAgentMessage.role != "bot",
        )
        .group_by(GroupAgentMessage.user_id)
        .order_by(func.count().desc(), GroupAgentMessage.user_id)
        .limit(AGENT_ACTIVITY_TOP_MEMBERS)
        .subquery()
    )
    leaders = (await session.execute(
        select(ranking, GroupAgentMessage.sender_name)
        .outerjoin(GroupAgentMessage, GroupAgentMessage.id == ranking.c.last_named)
        .order_by(ranking.c.messages.desc(), ranking.c.user_id)
    )).all()
    return {
        "groupId": str(group_id),
        "hours": hours,
        "buckets": buckets,
        "totals": {
            "members": sum(members for members, _ in series.values()),
            "bot": sum(bots for _, bots in series.values()),
            "activeMembers": leaders[0].active if leaders else 0,
        },
        "topMembers": [
            {"userId": str(row.user_id), "name": row.sender_name, "count": row.messages}
            for row in leaders
        ],
        "generatedAt": iso(now),
    }


async def agent_tool_usage(
    session: AsyncSession, group_id: int, *, now: datetime, days: int = 7
) -> dict[str, Any]:
    """最近 N 天 Agent 审计按工具与结果分类聚合，外加逐日趋势。

    结果先经 ``classify_audit_result`` 归为 成功 / 跳过 / 失败 / 待确认；主动
    发言的 ``wait/close`` 是正常的“不说话”决策，不能计入失败。
    """

    start = (now - timedelta(days=days - 1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    rows = (
        await session.execute(
            select(
                AgentAudit.tool_name, AgentAudit.result, AgentAudit.created_at
            ).where(
                AgentAudit.group_id == group_id,
                AgentAudit.created_at >= start,
            )
        )
    ).all()
    buckets = ("success", "skipped", "failed", "unknown")
    by_tool: dict[str, dict[str, int]] = {}
    daily = [
        {
            "day": (start + timedelta(days=index)).strftime("%Y-%m-%d"),
            **dict.fromkeys(buckets, 0),
        }
        for index in range(days)
    ]
    for tool_name, result, created_at in rows:
        outcome = classify_audit_result(result)
        entry = by_tool.setdefault(str(tool_name), dict.fromkeys(buckets, 0))
        entry[outcome] += 1
        if created_at is not None:
            index = (created_at.date() - start.date()).days
            if 0 <= index < days:
                daily[index][outcome] += 1
    tools = sorted(
        (
            {"toolName": name, **counts, "total": sum(counts.values())}
            for name, counts in by_tool.items()
        ),
        key=lambda item: (-item["total"], item["toolName"]),
    )
    return {
        "groupId": str(group_id),
        "days": days,
        "total": sum(item["total"] for item in tools),
        **{
            bucket: sum(item[bucket] for item in tools)
            for bucket in ("success", "skipped", "failed", "unknown")
        },
        "tools": tools,
        "daily": daily,
    }


def serialize_agent_audit(row: AgentAudit) -> dict[str, Any]:
    arguments = dict(row.arguments or {})
    trace_id = arguments.pop("_trace_id", None)
    return {
        "id": str(row.id),
        "groupId": str(row.group_id),
        "actorUserId": str(row.actor_user_id)
        if row.actor_user_id is not None
        else None,
        "toolName": row.tool_name,
        "arguments": arguments,
        "traceId": str(trace_id) if trace_id else None,
        "result": row.result,
        "outcome": classify_audit_result(row.result),
        "detail": row.detail,
        "createdAt": iso(row.created_at),
    }


def serialize_web_audit(row: WebAdminAudit) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "requestId": row.request_id,
        "actorSession": row.actor_session,
        "action": row.action,
        "resourceType": row.resource_type,
        "resourceId": row.resource_id,
        "result": row.result,
        "detail": row.detail,
        "createdAt": iso(row.created_at),
    }


async def load_visible_memory(
    session: AsyncSession, group_id: int, memory_id: int
) -> AgentMemory | None:
    scope = await group_visibility(session, group_id)
    return await session.scalar(
        select(AgentMemory).where(
            *scope.memories(),
            AgentMemory.id == memory_id,
        )
    )


async def delete_one_memory(
    session: AsyncSession, group_id: int, memory_id: int
) -> int:
    row = await load_visible_memory(session, group_id, memory_id)
    if row is None:
        return 0
    await session.delete(row)
    return 1
