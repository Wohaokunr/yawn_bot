"""Use the registered WebUI routes and actual session/CSRF checks with SQLite."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import timedelta
from http import HTTPStatus
from importlib import import_module
from typing import TYPE_CHECKING

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_webui import app_module, auth, guest_access

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_TG_GROUP = 123
_QQ_GROUP = 456
_OTHER_GROUP = -789
_TG_MEMBER = -9_007_199_254_740_993
_OPTED_OUT = -9_007_199_254_740_994
_OTHER_MEMBER = -9_007_199_254_740_995
_INACTIVE_MEMBER = -9_007_199_254_740_996
_QQ_MEMBER = 5511
_API = "/webui/api/v1/agent/groups"
_TG_MEMORY = f"{_API}/{_TG_GROUP}/memories"
_TG_MESSAGES = f"{_API}/{_TG_GROUP}/messages"


@pytest_asyncio.fixture
async def web(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, httpx.AsyncClient, str]]:
    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory, AgentPrivacy
    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.data_models.bot_user import BotUser
    from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
    from src.plugins.yawn_core.data_models.guest_access import (
        GuestAccessConfig,
        GuestGroupAccess,
    )
    from src.plugins.yawn_core.data_models.user_group import UserGroup
    from src.plugins.yawn_core.yawn_agent.context import now_beijing

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [
        cls.__table__
        for cls in (
            BotGroup,
            BotUser,
            UserGroup,
            AgentMemory,
            AgentPrivacy,
            GroupAgentMessage,
            GuestAccessConfig,
            GuestGroupAccess,
        )
    ]
    async with engine.begin() as db:
        await db.run_sync(
            lambda connection: BotGroup.metadata.create_all(connection, tables=tables)
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    expires = now_beijing() + timedelta(days=1)
    async with factory() as db:
        db.add_all(
            [
                BotGroup(group_id=_TG_GROUP, platform="telegram", platform_id="-10001"),
                BotGroup(group_id=_QQ_GROUP),
                BotGroup(
                    group_id=_OTHER_GROUP, platform="telegram", platform_id="-10002"
                ),
                BotUser(user_id=_QQ_MEMBER, platform_id="5511"),
                *(
                    BotUser(
                        user_id=user, platform="telegram", platform_id=str(5511 + index)
                    )
                    for index, user in enumerate(
                        (_TG_MEMBER, _OPTED_OUT, _OTHER_MEMBER, _INACTIVE_MEMBER)
                    )
                ),
                UserGroup(group_id=_TG_GROUP, user_id=_TG_MEMBER, is_active=True),
                UserGroup(group_id=_TG_GROUP, user_id=_OPTED_OUT, is_active=True),
                UserGroup(
                    group_id=_TG_GROUP, user_id=_INACTIVE_MEMBER, is_active=False
                ),
                UserGroup(group_id=_TG_GROUP, user_id=_QQ_MEMBER, is_active=True),
                UserGroup(group_id=_OTHER_GROUP, user_id=_OTHER_MEMBER, is_active=True),
                AgentPrivacy(group_id=_TG_GROUP, user_id=_OPTED_OUT, opted_out=True),
                AgentMemory(
                    group_id=_TG_GROUP,
                    subject_user_id=_OPTED_OUT,
                    memory_key="opted-out",
                    content="not visible",
                ),
                AgentMemory(
                    group_id=_OTHER_GROUP,
                    memory_key="separate",
                    content="outside the selected chat",
                ),
                GroupAgentMessage(
                    bot_id=7,
                    group_id=_TG_GROUP,
                    message_id=1,
                    user_id=_TG_MEMBER,
                    normalized_text="visible",
                    expires_at=expires,
                ),
                GroupAgentMessage(
                    bot_id=7,
                    group_id=_TG_GROUP,
                    message_id=2,
                    user_id=_OPTED_OUT,
                    normalized_text="opted-out",
                    expires_at=expires,
                ),
                GroupAgentMessage(
                    bot_id=7,
                    group_id=_OTHER_GROUP,
                    message_id=1,
                    user_id=_OTHER_MEMBER,
                    normalized_text="other group",
                    expires_at=expires,
                ),
                GuestAccessConfig(
                    id=1,
                    enabled=True,
                    credential_hash=guest_access.hash_guest_credential("test-guest"),
                    credential_version=7,
                ),
                GuestGroupAccess(group_id=_TG_GROUP),
            ]
        )
        await db.commit()

    @asynccontextmanager
    async def session() -> AsyncIterator[object]:
        async with factory() as db:
            yield db

    async def no_audit(**_arguments: object) -> None:
        pass

    async def no_notify(*_args: object, **_kwargs: object) -> None:
        pass

    for suffix in ("agent_memory_routes", "agent_message_routes", "guest_access"):
        monkeypatch.setattr(
            import_module(f"src.plugins.yawn_core.webui.{suffix}"),
            "get_session",
            session,
        )
    monkeypatch.setattr(app_module, "_record_request_audit", no_audit)
    monkeypatch.setattr(app_module.hub, "notify_change", no_notify)
    monkeypatch.setattr(auth.config, "webui_admin_token", SecretStr("x" * 40))
    monkeypatch.setattr(auth, "_server_key", lambda: b"t" * 32)

    app = FastAPI()
    app_module.register(app, include_spa=False)
    transport = httpx.ASGITransport(app=app)
    admin_cookie, admin_session = auth.create_session()
    guest_cookie, _ = auth.create_session(role="guest", credential_version=7)
    async with (
        httpx.AsyncClient(
            transport=transport,
            base_url="https://testserver",
            cookies={auth.COOKIE_NAME: admin_cookie},
        ) as admin,
        httpx.AsyncClient(
            transport=transport,
            base_url="https://testserver",
            cookies={auth.COOKIE_NAME: guest_cookie},
        ) as guest,
    ):
        yield admin, guest, admin_session.csrf_token
    await engine.dispose()


@pytest.mark.asyncio
async def test_existing_admin_memory_form_can_use_exact_members_in_a_telegram_group(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    admin, guest, csrf = web
    headers = {"X-CSRF-Token": csrf}
    body = {"type": "manual", "key": "local", "content": "文档整理"}
    assert (
        await admin.post(_TG_MEMORY, headers=headers, json=body)
    ).status_code == HTTPStatus.OK
    subject = {**body, "key": "owner", "subjectUserId": str(_TG_MEMBER)}
    assert (
        await admin.post(_TG_MEMORY, json=subject)
    ).status_code == HTTPStatus.FORBIDDEN
    assert (
        await guest.post(_TG_MEMORY, headers=headers, json=subject)
    ).status_code == HTTPStatus.FORBIDDEN

    response = await admin.post(_TG_MEMORY, headers=headers, json=subject)
    assert response.status_code == HTTPStatus.OK
    assert response.json()["data"]["subjectUserId"] == str(_TG_MEMBER)

    for unrelated in (_OTHER_MEMBER, _QQ_MEMBER, _INACTIVE_MEMBER, _OPTED_OUT):
        invalid = {**subject, "key": "invalid", "subjectUserId": str(unrelated)}
        assert (
            await admin.post(_TG_MEMORY, headers=headers, json=invalid)
        ).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        invalid = {**subject, "key": "unrelated", "relatedUserIds": [str(unrelated)]}
        assert (
            await admin.post(_TG_MEMORY, headers=headers, json=invalid)
        ).status_code == HTTPStatus.UNPROCESSABLE_ENTITY

    # QQ processing and its old positive subject contract do not change.
    qq_path = f"{_API}/{_QQ_GROUP}/memories"
    qq = await admin.post(
        qq_path, headers=headers, json={**body, "subjectUserId": _QQ_MEMBER}
    )
    assert qq.status_code == HTTPStatus.OK and qq.json()["data"][
        "subjectUserId"
    ] == str(_QQ_MEMBER)
    assert (
        await admin.post(qq_path, headers=headers, json=subject)
    ).status_code == HTTPStatus.UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_platform_labels_use_stored_group_without_changing_guest_projection(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    admin, guest, _ = web
    messages = (await admin.get(_TG_MESSAGES, params={"pageSize": 1})).json()
    assert messages["meta"]["platform"] == "telegram"
    assert messages["meta"]["total"] == 1
    assert [message["text"] for message in messages["data"]] == ["visible"]
    assert (await guest.get(_TG_MESSAGES)).status_code == HTTPStatus.FORBIDDEN
    memory = (await admin.get(_TG_MEMORY)).json()
    assert memory["data"] == [] and memory["meta"]["platform"] == "telegram"
    visitor = (await guest.get(_TG_MEMORY)).json()
    assert visitor == {"data": [], "meta": {"page": 1, "pageSize": 20, "total": 0}}
    assert (
        await guest.get(f"{_API}/{_OTHER_GROUP}/memories")
    ).status_code == HTTPStatus.FORBIDDEN
    qq = (await admin.get(f"{_API}/{_QQ_GROUP}/messages")).json()
    assert qq["data"] == [] and qq["meta"]["platform"] == "qq"
