# ruff: noqa: TC001, TID252
"""Agent 群配置和视觉模型状态接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status
from nonebot_plugin_orm import get_session

from ..data_models.group_agent_config import GroupAgentConfig
from ..llm import ai_config
from ..platform.identity import Platform
from ..yawn_agent.group.conversation import close_group_conversations
from ..yawn_agent.runtime.config_store import (
    agent_runtime_enabled,
    set_agent_runtime_enabled,
)
from .config import API_PATH
from .deps import (
    AdminReadSession,
    GroupAgentReadSession,
    GroupAgentWriteSession,
    ok,
)
from .hub import hub
from .manager_audit import note_manager_change
from .route_helpers import check_version, optimistic_write_lock, require_group
from .route_models import AgentConfigPatch
from .service import (
    TELEGRAM_MEMORY_GRANTS,
    agent_config_version,
    serialize_agent_config,
    telegram_agent_limits,
)

router = APIRouter(prefix=API_PATH)


async def _config_payload(
    db: Any, row: GroupAgentConfig | None, group_id: int, platform: str
) -> dict[str, Any]:
    payload = serialize_agent_config(row, group_id)
    payload["enabled"] = await agent_runtime_enabled(
        db, group_id, config=row, platform=platform
    )
    if platform == Platform.TELEGRAM:
        payload["limits"] = telegram_agent_limits()
        supported = payload["limits"]["privilegedTools"]
        payload["toolAllowlist"] = [
            key for key in payload["toolAllowlist"] if key in supported
        ]
    return payload


@router.get("/agent/groups/{group_id}/config")
async def get_agent_config(
    group_id: int, _session: GroupAgentReadSession
) -> dict[str, Any]:
    async with get_session() as db:
        group = await require_group(db, group_id)
        row = await db.get(GroupAgentConfig, group_id)
        result = await _config_payload(db, row, group_id, group.platform)
        return ok(result)


@router.patch("/agent/groups/{group_id}/config")
async def patch_agent_config(
    group_id: int, body: AgentConfigPatch, session: GroupAgentWriteSession
) -> dict[str, Any]:
    async with optimistic_write_lock, get_session() as db:
        group = await require_group(db, group_id)
        row = await db.get(GroupAgentConfig, group_id)
        check_version(row, body.version, version_of=agent_config_version)
        if group.platform != Platform.TELEGRAM and set(
            TELEGRAM_MEMORY_GRANTS
        ).intersection(body.tool_allowlist or ()):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "绑定群私聊授权仅适用于 Telegram 群",
            )
        if row is None:
            row = GroupAgentConfig(group_id=group_id)
            db.add(row)
        updates = body.model_dump(exclude_unset=True, exclude={"version"})
        if not updates:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "没有可更新的字段"
            )
        for field, value in updates.items():
            if field == "enabled":
                continue
            setattr(row, field, value)
        if "enabled" in updates:
            await set_agent_runtime_enabled(
                db,
                group_id,
                enabled=bool(updates["enabled"]),
                config=row,
            )
        await db.commit()
        await db.refresh(row)
        result = await _config_payload(db, row, group_id, group.platform)
        if updates.get("enabled") is False:
            close_group_conversations(group_id, reason="WebUI 关闭 Agent 总开关")
        elif updates.get("short_conversation_enabled") is False:
            close_group_conversations(group_id, reason="WebUI 关闭短会话续聊")
    note_manager_change(
        session,
        group_id,
        "agent_config",
        detail="、".join(sorted(updates)),
    )
    await hub.notify_change("agent_config", str(group_id), group_id=group_id)
    if "enabled" in updates:
        await hub.notify_change(
            "group_feature", f"{group_id}:group_agent", group_id=group_id
        )
    return ok(result)


@router.get("/agent/vision/status")
async def get_agent_vision_status(_session: AdminReadSession) -> dict[str, Any]:
    """识图诊断：现在走哪条识图路线、最近 24 小时取图成败与原因、对应的改法。

    只返回原因码、计数和非敏感配置，不含任何图片链接、本机路径或密钥。
    """

    from ..yawn_agent.group.turn_media import vision_route
    from ..yawn_agent.media import fetch as media_fetch
    from ..yawn_agent.media import memory as media_memory

    route = vision_route()
    stats = media_fetch.stats()
    reasons = [
        {
            "code": code,
            "count": count,
            "message": media_fetch.reason_text(code)[0],
            "hint": media_fetch.reason_text(code)[1],
        }
        for code, count in sorted(
            stats["reasons"].items(), key=lambda item: item[1], reverse=True
        )
    ]
    advice: list[str] = []
    if route.get("known_text_only"):
        advice.append(
            f"对话模型 {route['dialogue_model']} 只收文字，图片要靠识图模型先转述；"
            "如果它其实支持图片，把 AI_DEFAULT_MULTIMODAL 设为 supported。"
        )
    if route["route"] == "none":
        advice.append(
            "对话模型不支持图片，也没有配置识图模型：在环境配置里填 AI_VISION_MODEL，"
            "或把 AI_DEFAULT_MULTIMODAL 设为 supported 并换成支持图片的对话模型。"
        )
    if route["learned_unsupported"]:
        advice.append(
            "对话模型最近拒收了图片，接下来一小时自动改走识图转述；"
            "如果它其实支持图片，检查服务商是否开通了视觉能力。"
        )
    if not media_fetch.host_patterns():
        advice.append("AGENT_MEDIA_ALLOWED_HOSTS 是空的，群图片一律不会下载。")
    advice.extend(
        item["hint"]
        for item in reasons
        if item["code"] in {"protocol_local_only", "tls_failed", "host_blocked"}
    )
    return ok(
        {
            "route": route["route"],
            "dialogueProvider": route["dialogue_provider"],
            "dialogueModel": route["dialogue_model"],
            "dialogueMultimodal": route["dialogue_multimodal"],
            "learnedUnsupported": route["learned_unsupported"],
            "visionConfigured": route["vision_configured"],
            "visionProvider": route["vision_provider"],
            "visionModel": route["vision_model"],
            "stats": {
                "total": stats["total"],
                "loaded": stats["loaded"],
                "failed": stats["failed"],
                "via": stats["via"],
            },
            "reasons": reasons,
            "advice": list(dict.fromkeys(advice)),
            "settings": {
                "allowedHosts": list(media_fetch.host_patterns()),
                "httpFallback": bool(
                    getattr(ai_config, "agent_media_http_fallback", True)
                ),
                "urlPassthrough": bool(
                    getattr(ai_config, "agent_media_url_passthrough", True)
                ),
                "autoCaption": media_memory.auto_caption_mode(),
            },
            "captionMemory": media_memory.size(),
        }
    )
