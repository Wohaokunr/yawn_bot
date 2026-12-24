"""Native opt-in Bot code to HTTPS form, separate scoped session, no live services."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from loguru import logger
from nonebot.drivers import Response
from test_telegram_private_sticker_command import _directory, _index
from test_telegram_private_text_pilot import _STORAGE_ID, chat, pilot, platform, runtime
from test_telegram_private_transport import TELEGRAM_ID, _update

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from nonebot.drivers import Request

__all__ = ["chat", "pilot", "platform", "runtime"]

_ORIGIN = "https://testserver"
_PATH = "/webui/telegram-space"
_HEADERS = {"Origin": _ORIGIN}


def _scope(user_id: int = TELEGRAM_ID, canonical: int = _STORAGE_ID) -> Any:
    from src.plugins.yawn_core.platform.identity import (
        ChatIdentity,
        IdentityKind,
        Platform,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agent_identity,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.history import (
        TelegramTextHistoryKey,
    )

    identity = ChatIdentity(Platform.TELEGRAM, IdentityKind.USER, str(user_id))
    return TelegramTextHistoryKey(
        12, agent_identity.TelegramPrivateAgentIdentity(identity, canonical)
    )


@pytest_asyncio.fixture
async def web(
    pilot: Any, chat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[AsyncClient, Any, list[Request], Any]]:
    from src.plugins.yawn_core.private_chat_bridge import private_agent_config
    from src.plugins.yawn_core.webui import auth, telegram_space_routes
    from src.plugins.yawn_core.webui.app import register
    from src.plugins.yawn_core.webui.config import config
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_login as telegram_web_login,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        pilot_bootstrap as boot,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private.agenda import (
        TelegramAgendaItem,
        provision_telegram_private_agenda,
    )
    from src.plugins.yawn_telegram_ai_chat import register_private_text_pilot

    _, enable, _, bot = pilot
    await enable()
    bot.adapter.driver = nonebot.get_driver()
    bot.bot_config.api_server = "https://api.telegram.org/"
    monkeypatch.setattr(config, "webui_enabled", True)
    monkeypatch.setattr(config, "webui_public_url", f"{_ORIGIN}/webui")
    monkeypatch.setattr(private_agent_config, "private_agent_enabled", True)
    monkeypatch.setattr(private_agent_config, "private_agent_auto_reply", True)
    monkeypatch.setattr(boot, "get_session", chat.factory)
    monkeypatch.setattr(telegram_space_routes, "get_session", chat.factory)
    monkeypatch.setattr(
        telegram_web_login, "logins", telegram_web_login.TelegramWebLogins()
    )
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT", "1")
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT", f"12:{TELEGRAM_ID}:{_STORAGE_ID}"
    )
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT", str(tmp_path))
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_WEB_LOGIN", "1")
    monkeypatch.delenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START", raising=False)
    auth.reset_login_failures_for_tests()
    assert provision_telegram_private_agenda(
        tmp_path,
        _scope(),
        (TelegramAgendaItem(1, "task", "自己的待办 <示例>", None, done=False),),
    )
    assert provision_telegram_private_agenda(
        tmp_path,
        _scope(TELEGRAM_ID + 1, _STORAGE_ID - 1),
        (TelegramAgendaItem(1, "task", "其他账号的待办", None, done=False),),
    )
    sent: list[Request] = []

    async def request(_adapter: object, setup: Request) -> Response:
        # An injected wire: no credentials or requests ever leave the test.
        sent.append(setup)
        reply = {
            "message_id": 100 + len(sent),
            "chat": {"id": TELEGRAM_ID, "type": "private"},
        }
        return Response(200, content=json.dumps({"ok": True, "result": reply}))

    monkeypatch.setattr(type(bot.adapter), "request", request)
    complete = AsyncMock()
    matcher = boot.install_configured_telegram_private_pilot(
        register_private_text_pilot, complete=complete
    )
    assert matcher is not None
    app = FastAPI()
    register(app, include_spa=False)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=_ORIGIN
        ) as client:
            yield client, bot, sent, complete
    finally:
        matcher.destroy()
        auth.reset_login_failures_for_tests()


@pytest.mark.asyncio
async def test_login_options_require_active_platform_and_private_enrollment(
    web: tuple[AsyncClient, Any, list[Request], Any],
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.webui import auth_routes, deps

    client, *_ = web
    monkeypatch.setattr(auth_routes, "get_session", chat.factory)
    monkeypatch.setattr(auth_routes, "active_platforms", lambda: ["telegram"])
    monkeypatch.setattr(deps, "active_platforms", lambda: ["telegram"])
    url = "/webui/api/v1/auth/options"
    options = (await client.get(url)).json()["data"]
    assert set(options) == {"user", "guest", "telegram", "rememberDays"}
    assert options["telegram"] and not options["user"]
    monkeypatch.delenv("YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT")
    assert not (await client.get(url)).json()["data"]["telegram"]
    assert (await client.get(_PATH)).status_code == HTTPStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_private_bot_code_unlocks_only_own_telegram_session(
    web: tuple[AsyncClient, Any, list[Request], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.yawn_telegram_adapter import TELEGRAM_WEB_CODE

    client, bot, sent, complete = web
    logs: list[str] = []
    sink = logger.add(lambda entry: logs.append(str(entry)), level="DEBUG")
    try:
        await bot.adapter._Adapter__handle_update(bot, _update("/网页登录"))
        (send,) = sent
        assert send.url.path.endswith("/sendMessage")
        assert send.json is not None and send.json["chat_id"] == TELEGRAM_ID
        match = TELEGRAM_WEB_CODE.search(send.json["text"])
        assert match is not None
        code = match.group()
        pasted = _update(code)
        await bot.adapter._Adapter__handle_update(bot, pasted)
        quoted = _update("reply with private data")
        quoted["message"]["reply_to_message"] = pasted["message"]
        await bot.adapter._Adapter__handle_update(bot, quoted)
        assert sent == [send]
        complete.assert_not_awaited()
        assert all(code not in line for line in logs)
    finally:
        logger.remove(sink)

    before = await client.get(_PATH)
    assert "一次性码" in before.text and "自己的待办" not in before.text
    denied = await client.post(
        _PATH, data={"code": code}, headers={"Origin": "https://other.invalid"}
    )
    assert denied.status_code == HTTPStatus.FORBIDDEN
    granted = await client.post(_PATH, data={"code": code}, headers=_HEADERS)
    assert granted.status_code == HTTPStatus.SEE_OTHER and code not in granted.text
    cookie = granted.cookies["yawn_telegram_space"]
    cookie_header = granted.headers["set-cookie"].lower()
    assert (
        "secure" in cookie_header
        and "httponly" in cookie_header
        and "samesite=strict" in cookie_header
    )
    assert f"path={_PATH}" in cookie_header and code not in cookie_header
    page = await client.get(_PATH)
    assert "自己的待办 &lt;示例&gt;" in page.text and "其他账号的待办" not in page.text
    assert (
        str(TELEGRAM_ID) not in page.text
        and page.headers["cache-control"] == "no-store"
        and page.headers["referrer-policy"] == "same-origin"
    )
    reused = await client.post(_PATH, data={"code": code}, headers=_HEADERS)
    assert reused.status_code == HTTPStatus.UNAUTHORIZED and code not in reused.text
    for path in ("/webui/api/v1/me/dashboard", "/webui/api/v1/stickers"):
        old = await client.get(path, headers={"Cookie": f"yawn_webui_session={cookie}"})
        assert old.status_code == HTTPStatus.UNAUTHORIZED
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT", f"12:{TELEGRAM_ID}:{_STORAGE_ID - 1}"
    )
    assert "自己的待办" not in (await client.get(_PATH)).text
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT", f"12:{TELEGRAM_ID}:{_STORAGE_ID}"
    )
    assert "自己的待办" not in (await client.get(_PATH)).text


@pytest.mark.asyncio
async def test_qq_and_telegram_logins_keep_separate_sessions_in_one_browser(
    web: tuple[AsyncClient, Any, list[Request], Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core import webui_accounts as accounts
    from src.plugins.yawn_core import webui_devices as devices
    from src.plugins.yawn_core.webui.config import config
    from src.yawn_telegram_adapter import TELEGRAM_WEB_CODE

    client, bot, sent, _ = web
    monkeypatch.setattr(accounts, "ACCOUNTS_PATH", tmp_path / "qq-accounts.json")
    monkeypatch.setattr(devices, "DEVICES_PATH", tmp_path / "qq-devices.json")
    monkeypatch.setattr(accounts, "_SCRYPT_N", 2**10)
    monkeypatch.setattr(config, "webui_user_login_enabled", True)
    accounts.reset_for_tests()
    try:
        qq_id = 10001
        password = "Example-pass-for-test-97"
        accounts.set_password(qq_id, password, source="test")
        qq_api = "/webui/api/v1/auth"
        qq = await client.post(
            f"{qq_api}/user", json={"qq": str(qq_id), "password": password}
        )
        assert qq.status_code == HTTPStatus.OK
        qq_session = qq.json()["data"]
        assert (qq_session["role"], qq_session["userId"]) == ("user", str(qq_id))
        assert "自己的待办" not in (await client.get(_PATH)).text

        await bot.adapter._Adapter__handle_update(bot, _update("/网页登录"))
        (send,) = sent
        assert send.json is not None and send.json["chat_id"] == TELEGRAM_ID
        match = TELEGRAM_WEB_CODE.search(send.json["text"])
        assert match is not None
        telegram = await client.post(
            _PATH, data={"code": match.group()}, headers=_HEADERS
        )
        assert telegram.status_code == HTTPStatus.SEE_OTHER
        assert "自己的待办" in (await client.get(_PATH)).text
        still_qq = (await client.get(f"{qq_api}/session")).json()["data"]
        assert still_qq["userId"] == qq_session["userId"]
        assert (await client.post(f"{_PATH}/logout", headers=_HEADERS)).is_redirect
        assert "自己的待办" not in (await client.get(_PATH)).text
        assert (await client.get(f"{qq_api}/session")).status_code == HTTPStatus.OK
    finally:
        accounts.reset_for_tests()


@pytest.mark.asyncio
async def test_not_enrolled_forwarded_and_disabled_commands_never_send(
    web: tuple[AsyncClient, Any, list[Request], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, bot, sent, complete = web
    forwarded = _update("/网页登录")
    forwarded["message"]["forward_origin"] = {
        "type": "hidden_user",
        "sender_user_name": "Other",
        "date": 1,
    }
    await bot.adapter._Adapter__handle_update(bot, forwarded)
    monkeypatch.setenv(
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT", f"12:{TELEGRAM_ID + 1}:{_STORAGE_ID}"
    )
    await bot.adapter._Adapter__handle_update(bot, _update("/网页登录"))
    monkeypatch.delenv("YAWN_TELEGRAM_PRIVATE_WEB_LOGIN")
    await bot.adapter._Adapter__handle_update(bot, _update("/网页登录"))
    assert not sent
    complete.assert_not_awaited()
    assert (await client.get(_PATH)).status_code == HTTPStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_browser_rate_limit_and_logout_use_the_separate_session(
    web: tuple[AsyncClient, Any, list[Request], Any],
) -> None:
    from src.plugins.yawn_core.webui import auth
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_login as telegram_web_login,
    )

    client, _, _, _ = web
    code = telegram_web_login.logins.issue(_scope())
    assert code is not None
    for _ in range(5):
        bad = await client.post(_PATH, data={"code": "invalid"}, headers=_HEADERS)
        assert bad.status_code == HTTPStatus.UNAUTHORIZED
    limited = await client.post(_PATH, data={"code": code}, headers=_HEADERS)
    assert limited.status_code == HTTPStatus.TOO_MANY_REQUESTS
    # The rate-limited request did not redeem the code.
    auth.reset_login_failures_for_tests()
    authorized = await client.post(_PATH, data={"code": code}, headers=_HEADERS)
    assert authorized.status_code == HTTPStatus.SEE_OTHER
    assert (await client.post(f"{_PATH}/logout")).status_code == HTTPStatus.FORBIDDEN
    assert "自己的待办" in (await client.get(_PATH)).text
    logout = await client.post(f"{_PATH}/logout", headers=_HEADERS)
    assert logout.status_code == HTTPStatus.SEE_OTHER
    assert "自己的待办" not in (await client.get(_PATH)).text


def test_codes_expire_rotate_and_are_single_use(platform: Any) -> None:  # noqa: ARG001 - plugin
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.web_login import (
        CODE_SECONDS,
        TelegramWebLogins,
    )

    now = [datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()]
    codes = TelegramWebLogins(clock=lambda: now[0])
    valid = codes.issue(_scope())
    assert valid is not None
    assert codes.issue(_scope()) is None
    assert codes.redeem(valid) == _scope()
    assert codes.redeem(valid) is None
    now[0] += CODE_SECONDS
    expired = codes.issue(_scope())
    assert expired is not None
    now[0] += CODE_SECONDS
    assert codes.redeem(expired) is None


async def _login_space(client: AsyncClient) -> str:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_login as telegram_web_login,
    )

    code = telegram_web_login.logins.issue(_scope())
    assert code is not None
    login = await client.post(_PATH, data={"code": code}, headers=_HEADERS)
    assert login.status_code == HTTPStatus.SEE_OTHER
    return (await client.get(_PATH)).text


@pytest.mark.asyncio
async def test_task_buttons_use_the_signed_in_private_agenda_and_exact_state(
    web: tuple[AsyncClient, Any, list[Request], Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.data_models.timeutil import beijing_now
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_login as telegram_web_login,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        agenda as tasks,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    now = 0
    monkeypatch.setattr(
        telegram_web_login,
        "logins",
        telegram_web_login.TelegramWebLogins(clock=lambda: now),
    )
    client, _, _, complete = web
    page = await _login_space(client)
    refs = r'name="task" value="([0-9a-f]{64})"'
    (reference,) = re.findall(refs, page)
    endpoint = f"{_PATH}/tasks/status"
    request = {"task": reference}
    other = _scope(TELEGRAM_ID + 1, _STORAGE_ID - 1)
    before = tasks.load_telegram_private_agenda(tmp_path, other)
    original = tasks.load_telegram_private_agenda(tmp_path, _scope())
    assert original and before
    assert (
        await client.post(endpoint, data=request)
    ).status_code == HTTPStatus.FORBIDDEN
    opaque = await client.post(endpoint, data=request, headers={"Origin": "null"})
    assert opaque.status_code == HTTPStatus.FORBIDDEN
    posted = await client.post(endpoint, data=request, headers=_HEADERS)
    assert posted.status_code == HTTPStatus.SEE_OTHER
    after = (await client.get(_PATH)).text
    assert "已完成 · 1" in after and "自己的待办 &lt;示例&gt;" in after
    assert "其他账号的待办" not in after and "恢复" in after
    stale = await client.post(endpoint, data=request, headers=_HEADERS)
    assert stale.status_code == HTTPStatus.CONFLICT
    with pytest.raises(ToolError, match="待办已变化"):
        tasks.change_telegram_todo_status(
            tmp_path, _scope(), beijing_now(), original[0]
        )
    (restore,) = re.findall(refs, after)
    result = await client.post(endpoint, data={"task": restore}, headers=_HEADERS)
    assert result.status_code == HTTPStatus.SEE_OTHER
    assert tasks.load_telegram_private_agenda(tmp_path, _scope()) == original
    assert tasks.load_telegram_private_agenda(tmp_path, other) == before
    now += telegram_web_login.CODE_SECONDS
    await _login_space(client)
    assert (
        await client.post(endpoint, data=request, headers=_HEADERS)
    ).status_code == HTTPStatus.CONFLICT
    complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_reenabling_a_private_chat_cannot_revive_a_code_or_cookie(
    web: tuple[AsyncClient, Any, list[Request], Any],
    chat: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core import telegram_private_access as access
    from src.plugins.yawn_core.webui import telegram_private_access as admin
    from src.plugins.yawn_core.webui.auth import Session
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_login as telegram_web_login,
    )

    monkeypatch.setattr(admin, "get_session", chat.factory)
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_REQUIRE_START", "1")
    client, *_ = web
    bot_id = _scope().bot_id
    async with chat.factory() as db:
        await db.run_sync(
            lambda session: access.TelegramPrivateAccess.__table__.create(
                session.connection(), checkfirst=True
            )
        )
        await access.record_telegram_private_start(db, bot_id, TELEGRAM_ID, 5)
    assert "自己的待办" in await _login_space(client)
    async with chat.factory() as db:
        await access.record_telegram_private_block(db, bot_id, TELEGRAM_ID, 4)
    assert "自己的待办" in (await client.get(_PATH)).text
    operator = Session("test", "csrf", 0, 1, "admin")
    for revoked in (True, False):
        await admin.set_telegram_private_access(
            bot_id,
            TELEGRAM_ID,
            admin.TelegramPrivateAccessPatch(revoked=revoked),
            operator,
        )
    assert "自己的待办" not in (await client.get(_PATH)).text
    codes = telegram_web_login.logins
    other = _scope(TELEGRAM_ID + 1, _STORAGE_ID - 1)
    own_code, other_code = codes.issue(_scope()), codes.issue(other)
    assert own_code and other_code
    async with chat.factory() as db:
        await access.record_telegram_private_block(db, bot_id, TELEGRAM_ID, 6)
        await access.record_telegram_private_start(db, bot_id, TELEGRAM_ID, 7)
    assert codes.redeem(own_code) is None and codes.redeem(other_code) == other


def _sticker_refs(text: str) -> list[str]:
    return re.findall(r'name="sticker" value="([0-9a-f]{64})"', text)


@pytest.mark.asyncio
async def test_current_telegram_owner_can_disable_exactly_one_approved_sticker(
    web: tuple[AsyncClient, Any, list[Request], Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_login as telegram_web_login,
    )

    client, bot, sent, complete = web
    random_token = telegram_web_login.secrets.token_urlsafe
    session_token_bytes = 32
    monkeypatch.setattr(
        telegram_web_login.secrets,
        "token_urlsafe",
        lambda size: (
            "offline-sticker-session-22"
            if size == session_token_bytes
            else random_token(size)
        ),
    )
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_OUTBOUND", "1")
    own = _index(
        _directory(tmp_path, _scope()),
        fields={"origin": {"user_id": TELEGRAM_ID}},
        filename="private-wave.png",
    )
    payload = json.loads(own.read_bytes())
    first = payload["stickers"][0]
    payload["extra"] = {"retained": True}
    payload["stickers"].extend(
        [
            {**first, "id": "laugh", "name": "另一张", "aliases": []},
            {**first, "id": "pending", "name": "待审核素材", "status": "pending"},
        ]
    )
    own.write_text(json.dumps(payload), encoding="utf-8")
    foreign = _index(
        _directory(tmp_path, _scope(TELEGRAM_ID + 1, _STORAGE_ID - 1)),
        fields={"name": "别人的表情"},
    )
    qq = _index(tmp_path / "reactions", fields={"name": "QQ素材"})
    untouched = foreign.read_bytes(), qq.read_bytes()
    image = (own.parent / "private-wave.png").read_bytes()

    page = await _login_space(client)
    wave_ref, other_ref = _sticker_refs(page)
    assert "挥手" in page and "另一张" in page
    # The synthetic session creates a hash with a coincidental match to the fixture ID.
    assert str(TELEGRAM_ID) in other_ref
    page_without_refs = re.sub(
        r'(name="sticker" value=")[0-9a-f]{64}(")', r"\g<1>\g<2>", page
    )
    assert str(TELEGRAM_ID) not in page_without_refs
    assert all(
        value not in page
        for value in (
            "待审核素材",
            "别人的表情",
            "QQ素材",
            "private-wave.png",
            str(tmp_path),
        )
    )
    action = f"{_PATH}/stickers/disable"
    unauthorized = await client.post(
        action, data={"sticker": wave_ref}, headers={"Origin": "https://other.invalid"}
    )
    assert unauthorized.status_code == HTTPStatus.FORBIDDEN
    assert json.loads(own.read_bytes()) == payload
    changed = await client.post(action, data={"sticker": wave_ref}, headers=_HEADERS)
    assert changed.status_code == HTTPStatus.SEE_OTHER
    first["enabled"] = False
    assert json.loads(own.read_bytes()) == payload
    assert (foreign.read_bytes(), qq.read_bytes()) == untouched
    assert (own.parent / "private-wave.png").read_bytes() == image
    page = (await client.get(_PATH)).text
    assert "挥手 <span>已停用</span>" in page and _sticker_refs(page) == [other_ref]
    assert (
        await client.post(action, data={"sticker": wave_ref}, headers=_HEADERS)
    ).status_code == HTTPStatus.NOT_FOUND

    await bot.adapter._Adapter__handle_update(bot, _update("/表情 挥手"))
    (notice,) = sent
    assert notice.url.path.endswith("/sendMessage")
    assert notice.json is not None and "没有可用" in notice.json["text"]
    complete.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["session", "mapping", "symlink"])
async def test_sticker_write_refuses_revoked_or_redirected_scope(
    web: tuple[AsyncClient, Any, list[Request], Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revocation: str,
) -> None:
    from src.plugins.yawn_core.webui import telegram_space_routes as routes

    client, _, _, _ = web
    monkeypatch.setenv("AGENT_FILE_ROOT", str(tmp_path))
    own = _index(_directory(tmp_path, _scope()))
    foreign = _index(tmp_path / "reactions")
    own_before, foreign_before = own.read_bytes(), foreign.read_bytes()
    page = await _login_space(client)
    (reference,) = _sticker_refs(page)
    headers = dict(_HEADERS)
    if revocation == "session":
        token = client.cookies["yawn_telegram_space"]
        client.cookies.clear()
        headers["Cookie"] = f"yawn_webui_session={token}"
    elif revocation == "mapping":
        original = routes.read_scoped_private_stickers

        def read_then_revoke(root: Path) -> Any:
            rows = original(root)
            monkeypatch.setenv(
                "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT",
                f"12:{TELEGRAM_ID}:{_STORAGE_ID - 1}",
            )
            return rows

        monkeypatch.setattr(routes, "read_scoped_private_stickers", read_then_revoke)
    else:
        own.unlink()
        own.symlink_to(foreign)
    refused = await client.post(
        f"{_PATH}/stickers/disable", data={"sticker": reference}, headers=headers
    )
    assert refused.status_code == (
        HTTPStatus.NOT_FOUND if revocation == "symlink" else HTTPStatus.UNAUTHORIZED
    )
    assert own.read_bytes() == own_before and foreign.read_bytes() == foreign_before
    assert own.is_symlink() == (revocation == "symlink")


@pytest.mark.asyncio
async def test_private_login_alert_status_and_exact_confirmed_session_exit(
    web: tuple[AsyncClient, Any, list[Request], Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import (
        web_account as account,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import web_login as login

    client, bot, sent, complete = web
    monkeypatch.setenv("YAWN_TELEGRAM_PRIVATE_PILOT_PROFILE_ROOT", str(tmp_path))
    monkeypatch.setattr(account, "get_bots", lambda: {"12": bot})

    async def command(action: str, mid: int, reply: int = 0) -> str:
        raw = _update(f"/网页登录 {action}")
        raw["message"]["message_id"] = mid
        if reply:
            quote = _update(login.EXIT_PREVIEW)["message"]
            quote["message_id"] = reply
            quote["from"].update(id=12, is_bot=True)
            raw["message"]["reply_to_message"] = quote
        before = len(sent)
        await bot.adapter._Adapter__handle_update(bot, raw)
        assert len(sent) == before + 1
        assert sent[-1].json is not None
        return sent[-1].json["text"]

    assert "每次" in await command("提醒 每次", 12)
    code = login.logins.issue(_scope())
    assert code
    opened = await client.post(_PATH, data={"code": code}, headers=_HEADERS)
    assert opened.status_code == HTTPStatus.SEE_OTHER
    assert sent[-1].json and "刚刚有网页登录" in sent[-1].json["text"]
    assert account.account_view(_scope(), "sessions")["active_sessions"] == 1
    assert account.account_view(_scope(TELEGRAM_ID + 1), "sessions")[
        "active_sessions"
    ] == 0
    assert "会话：1" in await command("设备", 13)
    assert "不提醒" in await command("提醒 关闭", 14)
    assert await command("下线", 15) == login.EXIT_PREVIEW
    receipt = 100 + len(sent)
    assert "预览无效" in await command("确认下线", receipt + 1, receipt - 1)
    assert "自己的待办" in (await client.get(_PATH)).text
    assert "已下线" in await command("确认下线", receipt + 2, receipt)
    assert "自己的待办" not in (await client.get(_PATH)).text
    assert "预览无效" in await command("确认下线", receipt + 3, receipt)
    assert all(
        call.json and code not in str(call.json)
        and opened.cookies["yawn_telegram_space"] not in str(call.json)
        for call in sent
    )
    complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_exit_is_scoped_to_exact_credentials_and_stops_pending_redemption(
    platform: Any,  # noqa: ARG001
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import web_login as login

    now = 0
    store = login.TelegramWebLogins(clock=lambda: now)
    owner = _scope()
    code = store.issue(owner)
    assert code and store.preview_exit(owner, 10)
    store.bind_exit(owner, 10, 11)
    assert not store.confirm_exit(_scope(canonical=_STORAGE_ID - 1), 11)
    now += 35
    newer = store.issue(owner)
    assert newer and not store.confirm_exit(owner, 11)

    async def during_check(key: Any) -> bool:
        assert key == owner and store.preview_exit(owner, 12)
        store.bind_exit(owner, 12, 13)
        assert store.confirm_exit(owner, 13)
        return True

    assert await store.sign_in(newer, during_check) is None
    assert store.active_count(owner) == 0
