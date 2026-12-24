"""Use the registered WebUI routes and actual session/CSRF checks with SQLite."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta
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
_QQ_OPTED_OUT = 999
_API = "/webui/api/v1/agent/groups"
_TG_MEMORY = f"{_API}/{_TG_GROUP}/memories"
_TG_MESSAGES = f"{_API}/{_TG_GROUP}/messages"


@pytest_asyncio.fixture
async def web(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, httpx.AsyncClient, str]]:
    from src.plugins.yawn_core.data_models.agent_bot_bond import AgentBotBond
    from src.plugins.yawn_core.data_models.agent_memory import (
        AgentMemory,
        AgentPrivacy,
        AgentRelation,
    )
    from src.plugins.yawn_core.data_models.bot_group import BotGroup
    from src.plugins.yawn_core.data_models.bot_user import BotUser
    from src.plugins.yawn_core.data_models.group_agent_config import GroupAgentConfig
    from src.plugins.yawn_core.data_models.group_agent_message import GroupAgentMessage
    from src.plugins.yawn_core.data_models.group_feature import GroupFeature
    from src.plugins.yawn_core.data_models.guest_access import (
        GuestAccessConfig,
        GuestGroupAccess,
    )
    from src.plugins.yawn_core.data_models.user_feature import UserFeature
    from src.plugins.yawn_core.data_models.user_group import UserGroup
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [
        cls.__table__
        for cls in (
            BotGroup,
            BotUser,
            UserGroup,
            AgentMemory,
            AgentPrivacy,
            AgentRelation,
            AgentBotBond,
            UserFeature,
            GroupAgentConfig,
            GroupAgentMessage,
            GroupFeature,
            GuestAccessConfig,
            GuestGroupAccess,
        )
    ]
    async with engine.begin() as db:
        await db.run_sync(
            lambda connection: BotGroup.metadata.create_all(connection, tables=tables)
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    hour = now_beijing().replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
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
                AgentPrivacy(group_id=_QQ_GROUP, user_id=_QQ_OPTED_OUT, opted_out=True),
                AgentMemory(
                    id=1,
                    group_id=_TG_GROUP,
                    subject_user_id=_OPTED_OUT,
                    memory_key="opted-out",
                    content="not visible",
                ),
                AgentMemory(
                    id=2,
                    group_id=_OTHER_GROUP,
                    memory_key="separate",
                    content="outside the selected chat",
                ),
                AgentMemory(
                    id=3,
                    group_id=_TG_GROUP,
                    related_user_ids=[_OPTED_OUT],
                    memory_key="related",
                    content="hidden contributor",
                ),
                *(
                    AgentMemory(
                        id=index,
                        group_id=_TG_GROUP,
                        scope="gg00000000000007",
                        visibility=visibility,
                        memory_key=visibility,
                        content="receiver only",
                    )
                    for index, visibility in enumerate(
                        ("telegram_group", "telegram_internal", "internal"), start=4
                    )
                ),
                AgentMemory(
                    id=7,
                    group_id=_TG_GROUP,
                    memory_key="expired",
                    content="past",
                    expires_at=now_beijing() - timedelta(days=1),
                ),
                GroupAgentMessage(
                    bot_id=7,
                    group_id=_TG_GROUP,
                    message_id=1,
                    user_id=_TG_MEMBER,
                    received_at=hour,
                    normalized_text="visible",
                    expires_at=expires,
                ),
                GroupAgentMessage(
                    bot_id=7,
                    group_id=_TG_GROUP,
                    message_id=2,
                    user_id=_OPTED_OUT,
                    received_at=hour,
                    normalized_text="opted-out",
                    expires_at=expires,
                ),
                GroupAgentMessage(
                    bot_id=7,
                    group_id=_OTHER_GROUP,
                    message_id=1,
                    user_id=_OTHER_MEMBER,
                    received_at=hour + timedelta(hours=1),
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
                GuestGroupAccess(group_id=_QQ_GROUP),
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

    for suffix in (
        "agent_memory_routes",
        "agent_relation_routes",
        "agent_bond_routes",
        "agent_message_routes",
        "agent_privacy_routes",
        "groups",
        "guest_access_routes",
        "guest_access",
    ):
        monkeypatch.setattr(
            import_module(f"src.plugins.yawn_core.webui.{suffix}"),
            "get_session",
            session,
        )
    monkeypatch.setattr(guest_access, "active_platforms", lambda: ["qq", "telegram"])
    monkeypatch.setattr(
        import_module("src.plugins.yawn_core.platform.runtime"),
        "active_platforms", guest_access.active_platforms,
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
async def test_memory_writes_respect_the_same_scope_as_list_and_export(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    admin, _, csrf = web
    headers = {"X-CSRF-Token": csrf}
    body = {"type": "manual", "key": "visible", "content": "本周读书"}
    created = await admin.post(_TG_MEMORY, headers=headers, json=body)
    row = created.json()["data"]
    exported = (await admin.get(f"{_TG_MEMORY}/export")).json()["data"]
    assert [entry["id"] for entry in exported["memories"]] == [row["id"]]
    stats = (await admin.get(f"{_TG_MEMORY}/status")).json()["data"]
    assert stats["total"] == 1
    assert stats["oldestUpdatedAt"] == stats["newestUpdatedAt"] == row["updatedAt"]
    for hidden_id in range(1, 8):
        path = f"{_TG_MEMORY}/{hidden_id}"
        edited = await admin.put(path, headers=headers, json={"salience": 0.3})
        deleted = await admin.delete(path, headers=headers)
        assert edited.status_code == HTTPStatus.NOT_FOUND
        assert deleted.status_code == HTTPStatus.NOT_FOUND

    path = f"{_TG_MEMORY}/{row['id']}"
    edit = {"version": row["version"], "salience": 0.3}
    assert (
        await admin.put(path, headers=headers, json=edit)
    ).status_code == HTTPStatus.OK
    assert (await admin.delete(path, headers=headers)).status_code == HTTPStatus.OK
    assert (await admin.get(_TG_MEMORY)).json()["data"] == []
    empty = (await admin.get(f"{_TG_MEMORY}/status")).json()["data"]
    assert empty["total"] == empty["accessTotal"] == 0
    assert empty["oldestUpdatedAt"] is empty["newestUpdatedAt"] is None


@pytest.mark.asyncio
async def test_memory_subjects_aggregate_before_limiting_members(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
    from src.plugins.yawn_core.data_models.bot_user import BotUser
    from src.plugins.yawn_core.data_models.user_group import UserGroup
    from src.plugins.yawn_core.webui import agent_memory_routes as routes

    _, guest, _ = web
    updated = datetime(2026, 8, 23, 10)  # noqa: DTZ001
    expired_member = 444
    async with routes.get_session() as db:
        for user_id, name in ((111, "小明"), (222, "小红")):
            db.add(BotUser(user_id=user_id, nickname=name))
            db.add(UserGroup(group_id=_QQ_GROUP, user_id=user_id))
        # 隐藏条目比可见画像更新，过滤必须发生在截断前。
        for index, (user_id, kind) in enumerate(
            [
                (111, "bond"),
                (0, "summary"),
                (_QQ_OPTED_OUT, "profile"),
                (expired_member, "profile"),
                (111, "core"),
                (111, "profile"),
                (333, "manual"),
                (222, "profile"),
            ],
            start=-4,
        ):
            db.add(
                AgentMemory(
                    group_id=_QQ_GROUP,
                    subject_user_id=user_id,
                    memory_type=kind,
                    memory_key=str(index),
                    content="阅读",
                    updated_at=updated - timedelta(days=index),
                    expires_at=updated.replace(year=2000)
                    if user_id == expired_member
                    else None,
                )
            )
        await db.commit()
    preview = (await web[0].get(
        f"{_API}/{_QQ_GROUP}/memories",
        params={"subjectUserId": 111, "portraitOnly": True, "pageSize": 1},
    )).json()
    assert [row["type"] for row in preview["data"]] == ["core"]
    url = f"{_API}/{_QQ_GROUP}/memories/subjects"
    first = (await guest.get(url, params={"pageSize": 2})).json()
    last = (await guest.get(url, params={"pageSize": 2, "page": 2})).json()
    assert len(last["data"]) == 1
    assert (await guest.get(url, params={"search": "小红"})).json()["data"] == last[
        "data"
    ]
    assert (await guest.get(url, params={"subjectUserId": 222})).json()["data"] == last[
        "data"
    ]
    data = first["data"] + last["data"]
    assert first["meta"]["total"] == len(data)
    assert [entry["userId"] for entry in data] == ["111", "333", "222"]
    assert [entry["nickname"] for entry in data] == ["小明", "", "小红"]
    assert [entry["total"] for entry in data] == [2, 1, 1]
    assert preview["meta"]["total"] == data[0]["total"]
    assert data[0]["counts"] == {"profile": 1, "core": 1, "manual": 0}
    assert data[0]["updatedAt"] == "2026-08-23T10:00:00+08:00"
    assert data[1]["counts"]["manual"] == 1
    assert data[2]["counts"] == {"profile": 1, "core": 0, "manual": 0}


@pytest.mark.asyncio
async def test_qq_manual_memory_rejects_opted_out_members(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    admin, _, csrf = web
    for member in (
        {"subjectUserId": _QQ_OPTED_OUT},
        {"relatedUserIds": [_QQ_OPTED_OUT]},
    ):
        response = await admin.post(
            f"{_API}/{_QQ_GROUP}/memories",
            headers={"X-CSRF-Token": csrf},
            json={"type": "manual", "key": "private", "content": "阅读", **member},
        )
        assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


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
async def test_member_cleanup_cannot_target_group_wide_memory(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    admin, _, csrf = web
    headers = {"X-CSRF-Token": csrf}
    group = f"{_API}/{_TG_GROUP}"
    body = {"type": "manual", "key": "general", "content": "群共享信息"}
    created = await admin.post(_TG_MEMORY, headers=headers, json=body)
    assert created.status_code == HTTPStatus.OK
    for member in ("0", str(2**63)):
        deletion = await admin.delete(f"{group}/members/{member}/data", headers=headers)
        privacy = await admin.patch(
            f"{group}/privacy/{member}", json={"optedOut": True}, headers=headers
        )
        assert (
            deletion.status_code
            == privacy.status_code
            == HTTPStatus.UNPROCESSABLE_ENTITY
        )
    remaining = (await admin.get(_TG_MEMORY, params={"search": "群共享信息"})).json()
    assert remaining["meta"]["total"] == 1


@pytest.mark.asyncio
async def test_single_platform_hides_guest_grants_without_deleting_them(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.platform import runtime

    admin, guest, csrf = web
    platforms = ["telegram"]
    for module in (guest_access, runtime):
        monkeypatch.setattr(module, "active_platforms", lambda: platforms)
    policy = "/webui/api/v1/guest-access"
    managed = (await admin.get(f"{policy}/groups")).json()
    assert {row["groupId"]: row["guestAllowed"] for row in managed["data"]} == {
        str(_TG_GROUP): True,
        str(_OTHER_GROUP): False,
    }
    visible = (await guest.get("/webui/api/v1/guest/groups")).json()
    assert visible["meta"]["total"] == 1
    assert [group["groupId"] for group in visible["data"]] == [str(_TG_GROUP)]
    assert (await admin.get(policy)).json()["data"]["authorizedGroupCount"] == 1
    result = await admin.patch(
        f"{policy}/groups/{_QQ_GROUP}",
        headers={"X-CSRF-Token": csrf},
        json={"allowed": True},
    )
    assert result.status_code == HTTPStatus.CONFLICT
    link = f"{_API}/{_QQ_GROUP}/memories"
    assert (await guest.get(link)).status_code == HTTPStatus.FORBIDDEN
    assert (await guest.get(_TG_MEMORY)).status_code == HTTPStatus.OK
    platforms.append("qq")
    assert (await guest.get(link)).status_code == HTTPStatus.OK

    filters = {"platform": "telegram", "allowed": "false", "pageSize": 1}
    query = (await admin.get(f"{policy}/groups", params=filters)).json()
    assert query["meta"]["total"] == 1
    assert query["data"][0]["groupId"] == str(_OTHER_GROUP)
    direct = {"groupId": _TG_GROUP, "allowed": "true"}
    specific = (await admin.get(f"{policy}/groups", params=direct)).json()
    assert [row["groupId"] for row in specific["data"]] == [str(_TG_GROUP)]


@pytest.mark.asyncio
async def test_platform_labels_use_stored_group_without_changing_guest_projection(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    admin, guest, _ = web
    messages = (await admin.get(_TG_MESSAGES, params={"pageSize": 1})).json()
    assert messages["meta"]["platform"] == "telegram"
    # 旧的正数群号也必须遵守 Telegram 接收方隔离。
    graph = f"{_API}/{_TG_GROUP}/relations/graph"
    data = (await admin.get(graph)).json()["data"]
    assert not data["nodes"] and data["meta"]["receiverUnavailable"]
    assert "receiverUnavailable" not in (await guest.get(graph)).json()["data"]["meta"]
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


@pytest.mark.asyncio
async def test_activity_drilldown_matches_visible_messages_per_hour(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
) -> None:
    admin, guest, _ = web
    url = "/webui/api/v1/agent/activity"
    first = (await admin.get(_TG_MESSAGES)).json()["data"][0]
    start = datetime.fromisoformat(first["receivedAt"])
    query = {"hour": start.isoformat(), "platform": "telegram"}
    assert (await guest.get(url, params=query)).status_code == HTTPStatus.FORBIDDEN
    assert (await admin.get(url, params={**query, "platform": "qq"})).json()[
        "data"
    ] == []
    groups = (await admin.get(url, params=query)).json()["data"]
    assert groups == [{
        "groupId": str(_TG_GROUP), "groupName": None, "platform": "telegram",
        "members": 1, "bot": 0,
    }]
    assert (await admin.get(_TG_MESSAGES, params=query)).json()["data"] == [first]
    query["hour"] = (start + timedelta(hours=1)).isoformat()
    assert (await admin.get(_TG_MESSAGES, params=query)).json()["data"] == []
    assert (await admin.get(url, params=query)).json()["data"][0]["groupId"] == str(
        _OTHER_GROUP
    )


@pytest.mark.asyncio
async def test_scoped_group_story_portrait_and_edits_follow_receiver(
    web: tuple[httpx.AsyncClient, httpx.AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.data_models.agent_bot_bond import AgentBotBond
    from src.plugins.yawn_core.data_models.agent_memory import (
        AgentMemory,
        AgentRelation,
    )
    from src.plugins.yawn_core.data_models.guest_access import GuestGroupAccess
    from src.plugins.yawn_core.data_models.user_group import UserGroup
    from src.plugins.yawn_core.webui import agent_memory_routes, agent_route_helpers
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.memory.scope import (
        SCOPED_GROUP_VISIBILITY,
        TelegramMemoryReceiver,
    )

    admin, guest, csrf = web
    group, base = _OTHER_GROUP, f"{_API}/{_OTHER_GROUP}"
    first, second = (
        TelegramMemoryReceiver(group, -41, 601, -10002),
        TelegramMemoryReceiver(group, -42, 602, -10002),
    )
    selected: TelegramMemoryReceiver | None = first

    async def receiver(_db: object, gid: int) -> TelegramMemoryReceiver | None:
        assert gid == group
        return selected

    monkeypatch.setattr(
        agent_route_helpers, "telegram_group_compaction_receiver", receiver
    )
    async with agent_memory_routes.get_session() as db:
        db.add_all([
            UserGroup(group_id=group, user_id=_TG_MEMBER, is_active=True),
            GuestGroupAccess(group_id=group),
        ])
        for index, (bot, topic) in enumerate(((first, "读书"), (second, "绘画"))):
            db.add_all([
                AgentMemory(
                    id=100 + index, group_id=group, memory_key="hobby",
                    scope=bot.memory_scope, visibility=SCOPED_GROUP_VISIBILITY,
                    subject_user_id=_TG_MEMBER, related_user_ids=[_TG_MEMBER],
                    memory_type="profile", content=f"喜欢{topic}",
                ),
                AgentMemory(
                    id=102 + index, group_id=group, memory_key="tg_daily:2026-12-01",
                    scope=bot.memory_scope, visibility=SCOPED_GROUP_VISIBILITY,
                    related_user_ids=[_TG_MEMBER, _OTHER_MEMBER],
                    content=f"在聊{topic}计划",
                    expires_at=now_beijing() + timedelta(days=1),
                ),
                AgentRelation(
                    id=200 + index, group_id=group, receiver_bot_id=bot.bot_id,
                    subject_user_id=_TG_MEMBER, object_user_id=_OTHER_MEMBER,
                    relation_type="搭子", note=f"{topic}伙伴",
                ),
                AgentBotBond(
                    group_id=group, bot_id=bot.bot_id, user_id=_TG_MEMBER,
                    member_to_bot_count=1, bot_to_member_count=1, exchange_count=1,
                ),
            ])
        await db.commit()
    for active, topic, hidden in ((first, "读书", "绘画"), (second, "绘画", "读书")):
        selected = active
        data = (await admin.get(f"{base}/relations/graph")).json()["data"]
        assert data["background"]["text"] == f"在聊{topic}计划"
        assert data["agents"][0]["botId"] == str(active.bot_id)
        assert [entry["note"] for entry in data["edges"]] == [f"{topic}伙伴"]
        listed = (await admin.get(f"{base}/memories", params={
            "subjectUserId": str(_TG_MEMBER)
        })).json()
        assert listed["meta"]["total"] == 1
        assert listed["data"][0]["content"] == f"喜欢{topic}"
        subjects = (await admin.get(f"{base}/memories/subjects")).json()["data"]
        assert subjects[0]["counts"]["profile"] == 1
        exported = (await admin.get(f"{base}/memories/export")).json()["data"]
        assert topic in str(exported) and hidden not in str(exported)
    visitor = (await guest.get(f"{base}/relations/graph")).json()["data"]
    assert not visitor["edges"] and visitor.keys().isdisjoint({"background", "agents"})
    assert not (await guest.get(f"{base}/memories/subjects")).json()["data"]
    headers = {"X-CSRF-Token": csrf}
    for path in ("memories/100", "relations/200"):
        rejected = await admin.delete(f"{base}/{path}", headers=headers)
        assert rejected.status_code == HTTPStatus.NOT_FOUND
    created = await admin.post(
        f"{base}/memories", headers=headers, json={
            "subjectUserId": str(_TG_MEMBER), "type": "profile",
            "key": "skill", "content": "插画",
        }
    )
    assert created.status_code == HTTPStatus.OK

    async def add_relation() -> int:
        response = await admin.post(
            f"{base}/relations", headers=headers, json={
                "subjectUserId": str(_TG_MEMBER), "objectUserId": str(_OTHER_MEMBER),
                "type": "同学", "note": "画室认识",
            }
        )
        return response.status_code

    assert await add_relation() == HTTPStatus.OK
    mine = (await admin.get(f"{base}/memories/export")).json()["data"]
    assert "插画" in str(mine) and "画室认识" in str(mine)
    selected = first
    others = (await admin.get(f"{base}/memories/export")).json()["data"]
    assert "插画" not in str(others) and "画室认识" not in str(others)
    selected = None
    offline = (await admin.get(f"{base}/relations/graph")).json()["data"]
    assert not offline["edges"] and "background" not in offline
    assert await add_relation() == HTTPStatus.CONFLICT
