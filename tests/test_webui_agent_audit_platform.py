"""Filter only administrator-visible Agent audits with a real group identity."""

from __future__ import annotations

from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_webui_directory import G1, db

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from pytest import MonkeyPatch

__all__ = ["db"]


@pytest.mark.asyncio
async def test_agent_audits_filter_group_platform_before_paging(
    db: Any, monkeypatch: MonkeyPatch
) -> None:
    from src.plugins.yawn_core.data_models.agent_audit import AgentAudit
    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.data_models.web_admin_audit import WebAdminAudit
    from src.plugins.yawn_core.webui import audits, auth

    monkeypatch.setattr(auth, "_server_key", lambda: b"agent-audit-test-key")
    factory, _, _ = db
    tg_group = -1
    async with factory() as session:
        session.add(
            BotGroup(group_id=tg_group, platform="telegram", platform_id="-10012345")
        )
        await session.flush()
        session.add_all(
            [
                AgentAudit(group_id=tg_group, tool_name="tg_wait", result="wait"),
                AgentAudit(group_id=G1, tool_name="qq_success", result="success"),
                AgentAudit(group_id=tg_group, tool_name="tg_speak", result="speak"),
                # Simulate a pre-FK SQLite record: preserve it by default,
                # but do not claim a platform for it or include it in a filter.
                AgentAudit(
                    group_id=999_999, tool_name="unattributed", result="success"
                ),
                WebAdminAudit(
                    request_id="web-audit",
                    actor_session="test",
                    action="PATCH",
                    resource_type="group_agent",
                    resource_id=str(tg_group),
                ),
            ]
        )
        await session.commit()

    @asynccontextmanager
    async def get_session() -> AsyncIterator[Any]:
        async with factory() as session:
            yield session

    monkeypatch.setattr(audits, "get_session", get_session)
    app = FastAPI()
    app.include_router(audits.router)
    path = f"{audits.API_PATH}/agent/audits"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test"
    ) as client:
        selector = {"platform": "telegram"}
        assert (
            await client.get(path, params=selector)
        ).status_code == HTTPStatus.UNAUTHORIZED
        client.cookies.set(
            auth.COOKIE_NAME, auth.create_session(role="guest", credential_version=1)[0]
        )
        assert (
            await client.get(path, params=selector)
        ).status_code == HTTPStatus.FORBIDDEN
        client.cookies.set(auth.COOKIE_NAME, auth.create_session()[0])
        default = (await client.get(path)).json()
        expected = [
            ("unattributed", None),
            ("tg_speak", "telegram"),
            ("qq_success", "qq"),
            ("tg_wait", "telegram"),
        ]
        assert [
            (row["toolName"], row["platform"]) for row in default["data"]
        ] == expected
        assert default["meta"]["total"] == len(expected)
        page = (
            await client.get(path, params={**selector, "page": 2, "pageSize": 1})
        ).json()
        assert page["meta"]["total"] == sum(p == "telegram" for _, p in expected)
        assert [row["toolName"] for row in page["data"]] == ["tg_wait"]
        success = (
            await client.get(path, params={**selector, "result": "success"})
        ).json()
        assert [row["toolName"] for row in success["data"]] == ["tg_speak"]
        wrong = (await client.get(path, params={**selector, "groupId": G1})).json()
        assert wrong["meta"]["total"] == 0
        bad = await client.get(path, params={"platform": "unknown"})
        assert bad.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        legacy = (
            await client.get(f"{audits.API_PATH}/web-audits", params=selector)
        ).json()
        assert legacy["meta"]["total"] == 1 and "platform" not in legacy["data"][0]
