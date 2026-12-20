"""Platform status is an admin projection, not a dump of adapter internals."""

from __future__ import annotations

import importlib
from http import HTTPStatus

import nonebot
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nonebot.adapters.onebot.v11 import Adapter as QQAdapter
from nonebot.adapters.onebot.v11 import Bot as QQBot
from nonebot.adapters.telegram import Adapter as UpstreamTelegramAdapter
from nonebot.adapters.telegram import Bot as TelegramBot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.drivers import Request, Response
from nonebot.drivers.fastapi import FastAPIWebSocket
from pydantic import SecretStr

from src.yawn_telegram_adapter import Adapter as TelegramAdapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
if nonebot.get_plugin("yawn_core") is None:
    nonebot.load_from_toml("pyproject.toml")

app_module = importlib.import_module("src.plugins.yawn_core.webui.app")
auth = importlib.import_module("src.plugins.yawn_core.webui.auth")
routes = importlib.import_module("src.plugins.yawn_core.webui.platform_status_routes")
PATH = f"{routes.API_PATH}/platform-status"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(auth.config, "webui_admin_token", SecretStr("x" * 40))
    app = FastAPI()
    app_module.register(app, include_spa=False)
    return TestClient(app)


@pytest.fixture
def adapters(monkeypatch: pytest.MonkeyPatch) -> tuple[QQAdapter, TelegramAdapter]:
    # Real adapter types, no registered network listeners or live credentials.
    monkeypatch.setattr(QQAdapter, "_setup", lambda _self: None)
    monkeypatch.setattr(TelegramAdapter, "setup", lambda _self: None)
    qq = QQAdapter(nonebot.get_driver())
    tg = TelegramAdapter(nonebot.get_driver())
    monkeypatch.setattr(
        routes, "get_adapters", lambda: {qq.get_name(): qq, tg.get_name(): tg}
    )
    return qq, tg


@pytest.mark.parametrize(
    ("role", "code"),
    [
        (None, HTTPStatus.UNAUTHORIZED),
        ("guest", HTTPStatus.FORBIDDEN),
        ("user", HTTPStatus.FORBIDDEN),
    ],
)
def test_permissions_precede_registry_access(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, role: str | None, code: int
) -> None:
    monkeypatch.setattr(routes, "get_adapters", lambda: pytest.fail("read registry"))
    if role:
        cookie, _ = auth.create_session(
            role=role, credential_version=1, user_id=12345 if role == "user" else None
        )
        client.cookies.set(auth.COOKIE_NAME, cookie)
    assert client.get(PATH).status_code == code


@pytest.mark.asyncio
async def test_auto_scope_keeps_reverse_qq_after_disconnect(
    monkeypatch: pytest.MonkeyPatch,
    adapters: tuple[QQAdapter, TelegramAdapter],
) -> None:
    from src.plugins.yawn_core.platform import runtime

    qq, tg = adapters
    tg.adapter_config.telegram_bots = [BotConfig(token="1001:synthetic-private-token")]
    monkeypatch.setattr(runtime, "get_adapters", routes.get_adapters)
    monkeypatch.setattr(runtime, "_connected_adapters", set())
    assert runtime.active_platforms() == ["telegram"]
    bot = QQBot(qq, "1002")
    qq.bots[bot.self_id] = bot
    await runtime._note_connection(bot)
    assert runtime.active_platforms() == ["qq", "telegram"]
    qq.bots.clear()
    assert runtime.active_platforms() == ["qq", "telegram"]
    assert not runtime.adapter_status(qq)["online"]


def _admin(client: TestClient) -> None:
    cookie, _ = auth.create_session()
    client.cookies.set(auth.COOKIE_NAME, cookie)


def test_distinguishes_disabled_offline_and_not_loaded(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    adapters: tuple[QQAdapter, TelegramAdapter],
) -> None:
    _admin(client)
    _, tg = adapters
    tg.adapter_config.telegram_bots = []

    def row(platform: str, *, enabled: bool) -> dict[str, object]:
        return {
            "platform": platform,
            "enabled": enabled,
            "online": False,
            "bots": [],
            "lastError": None,
        }

    def rows() -> list[dict[str, object]]:
        response = client.get(PATH)
        assert response.status_code == HTTPStatus.OK
        return response.json()["data"]["platforms"]

    assert rows() == [row("qq", enabled=True), row("telegram", enabled=False)]
    tg.adapter_config.telegram_bots = [BotConfig(token="1001:private-secret")]
    assert rows() == [row("qq", enabled=True), row("telegram", enabled=True)]
    monkeypatch.setattr(routes, "get_adapters", dict)
    assert rows() == [row("qq", enabled=False), row("telegram", enabled=False)]


def test_projects_connections_and_never_returns_secrets(
    client: TestClient,
    adapters: tuple[QQAdapter, TelegramAdapter],
) -> None:
    _admin(client)
    qq, tg = adapters
    qq.onebot_config.onebot_access_token = "private-access-token"
    qq_bot = QQBot(qq, "12345")
    qq.bots[qq_bot.self_id] = qq_bot
    qq.connections[qq_bot.self_id] = object.__new__(FastAPIWebSocket)
    bad_qq = QQBot(qq, "private-access-token")
    qq.bots[bad_qq.self_id] = bad_qq
    tg.adapter_config.proxy = "https://secret-user:secret-password@example.invalid"
    tg.adapter_config.telegram_bots = [
        BotConfig(token="1001:secret-api-token", is_webhook=True),
        BotConfig(token="1002:secret-api-token"),
    ]
    for config, name in zip(
        tg.adapter_config.telegram_bots,
        ["ExampleBot", "1002:secret-api-token"],
        strict=True,
    ):
        bot_id = TelegramBot.get_bot_id_by_token(config.token)
        bot = TelegramBot(tg, bot_id, config=config)
        bot.username = name
        tg.bots[bot_id] = bot
    response = client.get(PATH)
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {
        "data": {
            "platforms": [
                {
                    "platform": "qq",
                    "enabled": True,
                    "online": True,
                    "bots": [
                        {"account": "", "mode": "unknown"},
                        {"account": "12345", "mode": "reverse_ws"},
                    ],
                    "lastError": None,
                },
                {
                    "platform": "telegram",
                    "enabled": True,
                    "online": True,
                    "bots": [
                        {"account": "", "mode": "polling"},
                        {"account": "ExampleBot", "mode": "webhook"},
                    ],
                    "lastError": None,
                },
            ]
        },
        "meta": {},
    }


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("transport_error", "transport_error"),
        ("credentials_rejected", "credentials_rejected"),
        ("polling_conflict", "polling_conflict"),
        ("upstream_error", "upstream_error"),
        ("synthetic-private-token@example.invalid", None),
        ({"unexpected": "synthetic-private-token"}, None),
    ],
)
def test_projects_only_allowlisted_telegram_connection_errors(
    client: TestClient,
    adapters: tuple[QQAdapter, TelegramAdapter],
    monkeypatch: pytest.MonkeyPatch,
    stored: object,
    expected: str | None,
) -> None:
    _admin(client)
    _, tg = adapters
    tg.adapter_config.telegram_bots = [BotConfig(token="1001:synthetic-private-token")]
    monkeypatch.setattr(
        TelegramAdapter, "last_connection_error", property(lambda _self: stored)
    )
    response = client.get(PATH)
    assert response.status_code == HTTPStatus.OK
    qq, telegram = response.json()["data"]["platforms"]
    assert qq["lastError"] is None
    assert telegram["lastError"] == expected
    assert "synthetic-private-token" not in response.text
    assert "example.invalid" not in response.text


@pytest.mark.asyncio
async def test_observed_telegram_conflict_is_projected_without_upstream_detail(
    client: TestClient,
    adapters: tuple[QQAdapter, TelegramAdapter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _admin(client)
    _, tg = adapters
    tg.adapter_config.telegram_bots = [BotConfig(token="1001:synthetic-private-token")]
    upstream_response = Response(
        HTTPStatus.CONFLICT, content=b"unexpected-upstream-secret"
    )

    async def upstream(_adapter: UpstreamTelegramAdapter, _req: Request) -> Response:
        return upstream_response

    monkeypatch.setattr(UpstreamTelegramAdapter, "request", upstream)
    req = Request(
        "POST", "https://example.invalid/bot1001:synthetic-private-token/getUpdates"
    )
    assert await tg.request(req) is upstream_response
    response = client.get(PATH)
    assert response.status_code == HTTPStatus.OK
    tg_status = response.json()["data"]["platforms"][1]
    assert tg_status["lastError"] == "polling_conflict"
    assert tg_status["online"] is False
    assert "unexpected-upstream-secret" not in response.text
    assert "synthetic-private-token" not in response.text


@pytest.mark.parametrize(
    ("check", "fields"),
    [
        (("disabled", "admin"), {"privacyMode": "disabled", "groupAdmin": "admin"}),
        (
            ("enabled", "not_admin"),
            {"privacyMode": "enabled", "groupAdmin": "not_admin"},
        ),
        (("unknown", "unknown"), {"privacyMode": "unknown", "groupAdmin": "unknown"}),
        (("private-token", "not_configured"), {"groupAdmin": "not_configured"}),
        (("disabled", {"role": "private-token"}), {"privacyMode": "disabled"}),
        (("private-token", "-12345678901"), {}),
        (("private-token",), {}),
        (None, {}),
    ],
)
def test_only_projects_allowlisted_startup_checks_for_the_matching_bot(
    client: TestClient,
    adapters: tuple[QQAdapter, TelegramAdapter],
    monkeypatch: pytest.MonkeyPatch,
    check: object,
    fields: dict[str, str],
) -> None:
    _admin(client)
    qq, tg = adapters
    qq.bots["1001"] = QQBot(qq, "1001")
    for bot_id in ("1001", "1002"):
        config = BotConfig(token=f"{bot_id}:private-token")
        bot = TelegramBot(tg, bot_id, config=config)
        bot.username = f"Bot{bot_id}"
        tg.bots[bot_id] = bot

    def cached(_self: object, bot_id: str) -> object:
        return check if bot_id == "1001" else None

    monkeypatch.setattr(TelegramAdapter, "startup_self_check", cached)
    monkeypatch.setattr(
        tg, "request", lambda *_: pytest.fail("unexpected upstream request")
    )
    response = client.get(PATH)
    assert response.status_code == HTTPStatus.OK
    qq_status, tg_status = response.json()["data"]["platforms"]
    assert qq_status["bots"] == [{"account": "1001", "mode": "unknown"}]
    assert tg_status["bots"] == [
        {"account": "Bot1001", "mode": "polling", **fields},
        {"account": "Bot1002", "mode": "polling"},
    ]
    assert "private-token" not in response.text
    assert "-12345678901" not in response.text
