# ruff: noqa: TC001,TID252
"""Environment editing and LLM connection-test endpoints."""

from __future__ import annotations

import asyncio
import os
import re
import signal
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, status
from nonebot import logger
from pydantic import ValidationError

from ..llm import LLMProviderConfig, test_llm_connection
from .config import API_PATH
from .deps import AdminReadSession, AdminWriteSession, ok
from .environment import (
    PROCESS_STARTED_AT,
    EnvironmentConflictError,
    EnvironmentValidationError,
    TelegramDriverUnavailableError,
    TelegramWebhookUnavailableError,
    load_environment,
    load_telegram_settings,
    pending_restart,
    resolve_llm_provider,
    restart_supported,
    update_environment,
    update_telegram_settings,
)
from .route_models import EnvironmentPatch, LLMConnectionTestBody, TelegramSettingsPatch

router = APIRouter(prefix=API_PATH)
_LLM_TEST_CONCURRENCY = asyncio.Semaphore(2)
# 给响应和审计留出写出的时间再退出
_RESTART_DELAY_SECONDS = 1.0
_restart_scheduled = False


def _system_status() -> dict[str, Any]:
    return {
        "restartSupported": restart_supported(),
        "restartScheduled": _restart_scheduled,
        "pendingRestart": pending_restart(),
        "startedAt": int(PROCESS_STARTED_AT),
        "uptimeSeconds": int(time.time() - PROCESS_STARTED_AT),
    }


def _terminate_for_restart() -> None:
    logger.warning("WebUI 请求重启：进程退出，由容器 restart 策略拉起")
    os.kill(os.getpid(), signal.SIGTERM)


@router.get("/environment")
async def get_environment(_session: AdminReadSession) -> dict[str, Any]:
    return ok(await asyncio.to_thread(load_environment))


def _valid_telegram_proxy(value: str) -> bool:
    # No connection test. Accept only proxy transports in the shipped HTTPX
    # install; credentials may be embedded in a URL but are never echoed.
    if not value.isascii() or any(not c.isprintable() or c.isspace() for c in value):
        return False
    try:
        url = urlsplit(value)
        return (
            url.scheme in {"http", "https"}
            and bool(url.hostname)
            and url.port != 0
            and url.path in {"", "/"}
            and not any(c in value for c in "?#\\")
        )
    except ValueError:  # Includes malformed IPv6 / invalid or out-of-range ports.
        return False


@router.get("/telegram-settings")
async def get_telegram_settings(_session: AdminReadSession) -> dict[str, Any]:
    return ok(await asyncio.to_thread(load_telegram_settings))


def _telegram_changes(body: TelegramSettingsPatch) -> list[tuple[str, str | None]]:
    token = body.token.get_secret_value() if body.token is not None else ""
    proxy = body.proxy.get_secret_value() if body.proxy is not None else ""
    if (body.disable and token.strip()) or (body.clear_proxy and proxy.strip()):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "不能同时设置与清除同一项"
        )
    changes: list[tuple[str, str | None]] = []
    if body.mode is not None:
        changes.append(("TELEGRAM_BOT_MODE", body.mode))
    if body.disable:
        changes.append(("TELEGRAM_BOT_TOKEN", ""))
    elif token.strip():
        if not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", token):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "Token 格式不正确"
            )
        changes.append(("TELEGRAM_BOT_TOKEN", token))
    if body.clear_proxy:
        changes.append(("TELEGRAM_PROXY", None))
    elif proxy.strip():
        if not _valid_telegram_proxy(proxy):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "代理地址格式不正确"
            )
        changes.append(("TELEGRAM_PROXY", proxy))
    return changes


@router.patch("/telegram-settings")
async def patch_telegram_settings(
    body: TelegramSettingsPatch, _session: AdminWriteSession
) -> dict[str, Any]:
    changes = _telegram_changes(body)
    try:
        snapshot = await asyncio.to_thread(
            update_telegram_settings, body.version, changes
        )
    except EnvironmentConflictError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "配置已变更或不受本页管理，请刷新"
        ) from None
    except TelegramDriverUnavailableError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "请先在 DRIVER 中配置 +~httpx，再设置单 Bot Token",
        ) from None
    except TelegramWebhookUnavailableError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Webhook 需要单 Bot Token、部署端 HTTPS 源站和 FastAPI + HTTPX 驱动",
        ) from None
    except EnvironmentValidationError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "配置值无效，未保存"
        ) from None
    return ok(snapshot)


@router.get("/system/status")
async def get_system_status(_session: AdminReadSession) -> dict[str, Any]:
    return ok(await asyncio.to_thread(_system_status))


@router.post("/system/restart")
async def restart_system(_session: AdminWriteSession) -> dict[str, Any]:
    """只在容器托管（YAWNBOT_SUPERVISED=1）时允许：退出后由 restart 策略拉起。"""

    global _restart_scheduled  # noqa: PLW0603
    if not restart_supported():
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "当前运行方式不支持从 WebUI 重启，请在服务器上手动重启 YawnBot",
        )
    if not _restart_scheduled:
        _restart_scheduled = True
        asyncio.get_running_loop().call_later(
            _RESTART_DELAY_SECONDS, _terminate_for_restart
        )
    return ok({"scheduled": True, "startedAt": int(PROCESS_STARTED_AT)})


@router.patch("/environment")
async def patch_environment(
    body: EnvironmentPatch, _session: AdminWriteSession
) -> dict[str, Any]:
    if any(item.key == "TELEGRAM_WEBHOOK_URL" for item in body.changes):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Webhook 源站只能在部署端配置"
        )
    if any(
        item.key.upper() == "TELEGRAM_SELF_CHECK_GROUP_IDS" for item in body.changes
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Telegram 自检群仅可在部署端配置"
        )
    if any(
        item.key.upper()
        in {"TELEGRAM_GROUP_CAPTURE_TARGET", "TELEGRAM_GROUP_MEMORY_COMPACTION"}
        for item in body.changes
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Telegram 群采集授权仅可在部署端配置"
        )
    if any(item.key == "TELEGRAM_BOT_MODE" for item in body.changes):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "请通过平台连接页修改 Telegram 模式"
        )
    try:
        result = await asyncio.to_thread(
            update_environment,
            body.version,
            [(item.key, item.value) for item in body.changes],
            (
                [
                    item.model_dump(by_alias=True, exclude_unset=True)
                    for item in body.providers
                ]
                if body.providers is not None
                else None
            ),
        )
    except EnvironmentConflictError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "环境配置已被其他操作修改，请刷新后重试"
        ) from exc
    except EnvironmentValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    return ok(result)


@router.post("/llm/test")
async def test_llm(
    body: LLMConnectionTestBody, _session: AdminWriteSession
) -> dict[str, Any]:
    stored_base_url = ""
    stored_proxy = False
    stored_api_key: str | None = None
    try:
        stored_base_url, stored_api_key, stored_proxy = await asyncio.to_thread(
            resolve_llm_provider, body.provider_id
        )
    except EnvironmentValidationError:
        if body.base_url is None or "api_key" not in body.model_fields_set:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "新提供商测试必须填写 Base URL 和 API Key",
            ) from None

    base_url = (body.base_url or stored_base_url).strip().rstrip("/")
    api_key = (
        body.api_key
        if "api_key" in body.model_fields_set
        else stored_api_key
    )
    if not api_key:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "该提供商尚未配置 API Key"
        )
    try:
        validated = LLMProviderConfig(id=body.provider_id, base_url=base_url)
        async with _LLM_TEST_CONCURRENCY:
            elapsed_ms = await test_llm_connection(
                base_url=validated.base_url,
                proxy_pool=stored_proxy if body.proxy_pool is None else body.proxy_pool,
                api_key=api_key,
                model=body.model.strip(),
                api=body.api,
                timeout=10.0,
            )
    except ValidationError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Base URL 格式不正确"
        ) from exc
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT, "连接测试超时（10 秒）"
        ) from exc
    except Exception as exc:
        message = str(exc).replace(api_key, "[REDACTED]")[:500]
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"连接测试失败：{message or type(exc).__name__}",
        ) from exc
    return ok({"success": True, "latencyMs": round(elapsed_ms, 1)})
