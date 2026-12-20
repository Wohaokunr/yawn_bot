# ruff: noqa: TC002,TC003
"""单进程 WebSocket 状态广播。"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import WebSocket
from nonebot import logger

# 单客户端发送上限：超过即视为卡死连接并断开。
_SEND_TIMEOUT_SECONDS = 2.0

_GROUP_SCOPED_RESOURCES = frozenset(
    {
        "agent_config",
        "agent_persona",
        "agent_memory",
        "agent_group_data",
        "agent_member_data",
        "agent_relation",
        "agent_bond",
        "group_feature",
        "user_feature",
    }
)


class GroupScopeRequiredError(ValueError):
    def __init__(self, resource: str) -> None:
        super().__init__(
            f"group-scoped entity change requires explicit group_id: {resource}"
        )


class WebUIHub:
    def __init__(self) -> None:
        self._clients: dict[WebSocket, tuple[str, asyncio.Lock]] = {}
        self._task: asyncio.Task[None] | None = None

    async def connect(self, websocket: WebSocket, session_id: str) -> None:
        await websocket.accept()
        self._clients[websocket] = (session_id, asyncio.Lock())

    async def close_session(self, session_id: str) -> None:
        sockets = [ws for ws, (sid, _) in self._clients.items() if sid == session_id]
        await asyncio.gather(*(self.close(ws, 4002) for ws in sockets))

    async def close(self, websocket: WebSocket, code: int) -> None:
        if self._clients.pop(websocket, None) is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    websocket.close(code=code), timeout=_SEND_TIMEOUT_SECONDS
                )

    def disconnect(self, websocket: WebSocket) -> None:
        self._clients.pop(websocket, None)

    async def send(self, websocket: WebSocket, payload: dict[str, Any]) -> None:
        client = self._clients.get(websocket)
        if client is not None:
            async with client[1]:
                if websocket in self._clients:
                    await websocket.send_json(payload)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        """并发推送给所有客户端；单个卡住的连接超时后被断开，不拖住写接口。"""

        clients = tuple(self._clients)
        if not clients:
            return

        async def deliver(websocket: WebSocket) -> None:
            try:
                await asyncio.wait_for(
                    self.send(websocket, payload), timeout=_SEND_TIMEOUT_SECONDS
                )
            except Exception:  # noqa: BLE001
                logger.debug("WebUI 广播失败或超时，将断开该客户端", exc_info=True)
                await self.close(websocket, 1011)

        await asyncio.gather(*(deliver(websocket) for websocket in clients))

    async def notify_change(
        self,
        resource: str,
        entity_id: str | None = None,
        *,
        group_id: int | str | None = None,
    ) -> None:
        """广播资源变化；scope 描述查询所属范围，entityId 描述具体实体。

        group_id 与 entity_id 分开，避免过去把群号、关系 ID、用户 ID 都塞进
        resourceId 后让前端无法判断一次变化是否属于当前页面。
        """

        if resource in _GROUP_SCOPED_RESOURCES and group_id is None:
            raise GroupScopeRequiredError(resource)
        scope = {"groupId": str(group_id)} if group_id is not None else None
        await self.broadcast(
            {
                "type": "entity.changed",
                "data": {
                    "resource": resource,
                    "scope": scope,
                    "entityId": entity_id,
                },
            }
        )

    def start(self, snapshot: Callable[[], Awaitable[dict[str, Any]]]) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(snapshot))

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self, snapshot: Callable[[], Awaitable[dict[str, Any]]]) -> None:
        while True:
            await asyncio.sleep(5)
            if not self._clients:
                continue
            try:
                await self.broadcast(
                    {"type": "overview.updated", "data": await snapshot()}
                )
            except Exception:  # noqa: BLE001
                logger.debug("WebUI 快照轮询失败，等待下一轮", exc_info=True)


hub = WebUIHub()
