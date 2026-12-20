"""仅运维可见的连接状态与部署选项。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter
from nonebot import get_adapters

from src.plugins.yawn_core.platform.runtime import platform_rows

from .config import API_PATH
from .deps import AdminReadSession, ok
from .environment import deployment_settings

router = APIRouter(prefix=API_PATH)


@router.get("/platform-status")
async def get_platform_status(_session: AdminReadSession) -> dict[str, Any]:
    return ok({"platforms": platform_rows(get_adapters())})


@router.get("/deployment")
async def get_deployment(_session: AdminReadSession) -> dict[str, Any]:
    return ok(await asyncio.to_thread(deployment_settings))
