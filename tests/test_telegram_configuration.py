"""双平台启用配置与适配器注册，可在没有真实令牌时离线验证。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter as QQAdapter
from nonebot.config import Config, Env
from nonebot.drivers import combine_driver
from nonebot.drivers.fastapi import Driver
from nonebot.drivers.httpx import Mixin as HttpxMixin

if TYPE_CHECKING:
    from nonebot.adapters.telegram import Bot

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.yawn_telegram_adapter import Adapter


@pytest.mark.parametrize(
    ("token", "legacy_id", "selected_id"),
    [
        ("", "", ""),
        ("   ", "", ""),
        (" 123:synthetic  ", "", "123"),
        ("", "234", "234"),
        ("123:synthetic", "234", "234"),
    ],
)
def test_polling_config_preserves_qq_and_whole_list_precedence(
    token: str, legacy_id: str, selected_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered_ids = []

    def capture(_adapter: Adapter, bot: Bot) -> None:
        registered_ids.append(bot.self_id)

    monkeypatch.setattr(Adapter, "setup_polling", capture)
    combo = combine_driver(Driver, HttpxMixin)
    driver = combo(
        Env(),
        Config(
            _env_file=None,
            telegram_bot_token=token,
            telegram_bots=[{"token": f"{legacy_id}:stub"}] if legacy_id else [],
        ),
    )
    monkeypatch.setattr(driver, "_adapters", {})
    # OneBot 通过 NoneBot 的全局 driver 读取配置，不能依赖其他测试先初始化。
    monkeypatch.setattr(nonebot, "_driver", driver)
    driver.register_adapter(QQAdapter)
    driver.register_adapter(Adapter)
    assert set(driver._adapters) == {"OneBot V11", "Telegram"}
    paths = {route.path for route in driver.server_app.routes}
    assert "/onebot/v11/ws" in paths
    assert "/telegram" not in paths
    assert registered_ids == ([selected_id] if selected_id else [])


def test_invalid_single_token_and_missing_http_driver_do_not_expose_token() -> None:
    value = "synthetic secret with invalid spaces"
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN 格式无效") as error:
        Adapter(Driver(Env(), Config(_env_file=None, telegram_bot_token=value)))
    assert value not in str(error.value)

    with pytest.raises(ValueError, match=r"追加 \+~httpx"):
        Adapter(Driver(Env(), Config(_env_file=None, telegram_bot_token="123:stub")))


@pytest.mark.parametrize(
    ("token", "bots", "expected"),
    [
        ("", "[]", []),
        ("123:synthetic", "[]", ["123"]),
        ("123:synthetic", '[{"token":"234:stub"}]', ["234"]),
    ],
)
def test_compose_process_env_registers_polling_without_dotenv_or_napcat(
    token: str,
    bots: str,
    expected: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Compose env_file exports OS variables; there is no /app/.env in the image.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", token)
    monkeypatch.setenv("TELEGRAM_BOTS", bots)
    seen: list[str] = []
    monkeypatch.setattr(
        Adapter, "setup_polling", lambda _adapter, bot: seen.append(bot.self_id)
    )
    driver = combine_driver(Driver, HttpxMixin)(Env(), Config(_env_file=None))
    monkeypatch.setattr(driver, "_adapters", {})
    driver.register_adapter(Adapter)
    assert seen == expected
    # 不把进程注入的凭据回填到可能被 DEBUG 记录的全局配置。
    assert "synthetic" not in repr(driver.config.model_dump())
    assert "234:stub" not in repr(driver.config.model_dump())


def test_invalid_compose_bot_list_does_not_echo_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = '[{"token":"123:synthetic-secret","is_webhook":"invalid"}]'
    monkeypatch.setenv("TELEGRAM_BOTS", raw)
    with pytest.raises(ValueError, match="TELEGRAM_BOTS 格式无效") as error:
        Adapter(Driver(Env(), Config(_env_file=None)))
    assert "synthetic-secret" not in str(error.value)


def test_compose_polling_honors_explicit_proxy_without_exposing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxy = "http://user:synthetic-proxy@localhost:8080"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:stub")
    monkeypatch.setenv("TELEGRAM_BOTS", "[]")
    monkeypatch.setenv("TELEGRAM_PROXY", proxy)
    monkeypatch.setattr(Adapter, "setup_polling", lambda *_: None)
    driver = combine_driver(Driver, HttpxMixin)(Env(), Config(_env_file=None))
    assert Adapter(driver).adapter_config.proxy == proxy
    assert "synthetic-proxy" not in repr(driver.config.model_dump())


def test_compose_fallback_never_enables_webhooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOTS", '[{"token":"234:stub","is_webhook":true}]')
    with pytest.raises(ValueError, match="仅支持 Telegram 轮询") as error:
        Adapter(Driver(Env(), Config(_env_file=None)))
    assert "234:stub" not in str(error.value)


@pytest.mark.parametrize("startup", ["native", "managed_docker"])
def test_saved_single_bot_settings_are_used_at_next_start_only(
    startup: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Replay the WebUI's managed assignments with both startup input modes."""
    from dotenv import dotenv_values

    managed_docker = startup == "managed_docker"
    monkeypatch.chdir(tmp_path)
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOTS", "TELEGRAM_PROXY", "PROXY"):
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / ".env"
    seen: list[str] = []
    proxy = "http://user:synthetic@localhost:8080"
    monkeypatch.setattr(
        Adapter, "setup_polling", lambda _adapter, bot: seen.append(bot.self_id)
    )

    def start() -> Adapter:
        # Native NoneBot reads dotenv. The managed Docker loader exports it
        # before starting a new process, with no in-image dotenv file.
        with monkeypatch.context() as child:
            for key, value in dotenv_values(env_file).items():
                if managed_docker and value is not None:
                    child.setenv(key, value)
            driver = combine_driver(Driver, HttpxMixin)(
                Env(), Config(_env_file=None if managed_docker else env_file)
            )
            return Adapter(driver)

    env_file.write_text('TELEGRAM_BOT_TOKEN=""\nTELEGRAM_BOTS=[]\n')
    original = start()
    env_file.write_text(
        f'TELEGRAM_BOT_TOKEN="123:synthetic"\nTELEGRAM_BOTS=[]\n'
        f'TELEGRAM_PROXY="{proxy}"\n'
    )
    assert not original.adapter_config.telegram_bots
    assert not seen
    enabled = start()
    assert seen == ["123"]
    assert enabled.adapter_config.proxy == proxy

    env_file.write_text('TELEGRAM_BOT_TOKEN="123:synthetic"\nTELEGRAM_BOTS=[]\n')
    assert enabled.adapter_config.proxy == proxy
    unproxied = start()
    assert unproxied.adapter_config.telegram_bots
    assert unproxied.adapter_config.proxy is None

    env_file.write_text('TELEGRAM_BOT_TOKEN=""\nTELEGRAM_BOTS=[]\n')
    assert unproxied.adapter_config.telegram_bots
    disabled = start()
    assert seen == ["123", "123"]
    assert not disabled.adapter_config.telegram_bots
    assert disabled.adapter_config.proxy is None


@pytest.mark.parametrize(
    ("method", "status", "expected"),
    [
        ("getMe", 401, "credentials_rejected"),
        ("setWebhook", 403, "credentials_rejected"),
        ("deleteWebhook", 409, "upstream_error"),
        ("getUpdates", 409, "polling_conflict"),
        ("getUpdates", 429, "upstream_error"),
        ("getMe", 503, "upstream_error"),
        ("sendMessage", 401, None),
    ],
)
@pytest.mark.asyncio
async def test_only_connection_responses_update_safe_history(
    monkeypatch: pytest.MonkeyPatch, method: str, status: int, expected: str | None
) -> None:
    from unittest.mock import AsyncMock

    from nonebot.adapters.telegram import Adapter as TelegramAdapter
    from nonebot.drivers import Request, Response

    # No startup/network; exercise the real project adapter wrapper.
    adapter = object.__new__(Adapter)
    other = object.__new__(Adapter)
    req = Request("POST", f"https://example.invalid/bot123:synthetic/{method}")
    original = Response(status, content=b"synthetic-credential-and-user-content")
    transport = AsyncMock(return_value=original)
    monkeypatch.setattr(TelegramAdapter, "request", transport)
    assert await adapter.request(req) is original
    transport.assert_awaited_once_with(req)
    assert adapter.last_connection_error == expected
    assert other.last_connection_error is None


@pytest.mark.asyncio
async def test_connection_history_retains_latest_failure_without_affecting_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from nonebot.adapters.telegram import Adapter as TelegramAdapter
    from nonebot.drivers import Request, Response, Timeout

    adapter = object.__new__(Adapter)
    poll = Request(
        "POST",
        "https://example.invalid/bot123:synthetic/getUpdates",
        json={"timeout": "30"},
    )
    empty, success = Response(200, content=b""), Response(200, content=b'{"result":[]}')
    error = OSError("synthetic-credential-in-error")
    transport = AsyncMock(side_effect=[empty, asyncio.CancelledError(), error, success])
    monkeypatch.setattr(TelegramAdapter, "request", transport)

    assert await adapter.request(poll) is empty
    assert adapter.last_connection_error == "upstream_error"
    assert isinstance(poll.timeout, Timeout)
    assert poll.timeout.read == 35  # noqa: PLR2004 - wait 30 seconds plus transport grace
    with pytest.raises(asyncio.CancelledError):
        await adapter.request(poll)
    assert adapter.last_connection_error == "upstream_error"
    with pytest.raises(OSError) as failed:
        await adapter.request(poll)
    assert failed.value is error
    assert adapter.last_connection_error == "transport_error"
    assert await adapter.request(poll) is success
    assert adapter.last_connection_error == "transport_error"


@pytest.mark.parametrize("startup", ["native", "managed_docker"])
def test_single_bot_webhook_uses_upstream_authenticated_route(
    startup: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from http import HTTPStatus

    from fastapi.testclient import TestClient

    managed_docker = startup == "managed_docker"
    monkeypatch.chdir(tmp_path)
    cfg = {
        "TELEGRAM_BOT_TOKEN": "123:synthetic",
        "TELEGRAM_BOT_MODE": "webhook",
        "TELEGRAM_BOTS": "[]",
        "TELEGRAM_WEBHOOK_URL": "https://bot.example.com",
    }
    env_file = tmp_path / ".env"
    env_file.write_text("".join(f"{key}={value}\n" for key, value in cfg.items()))
    for key, value in cfg.items():
        if managed_docker:
            monkeypatch.setenv(key, value)
        else:
            monkeypatch.delenv(key, raising=False)

    parsed = Config(_env_file=None if managed_docker else env_file)
    driver = combine_driver(Driver, HttpxMixin)(Env(), parsed)
    assert isinstance(driver, Driver)
    monkeypatch.setattr(driver, "_adapters", {})
    monkeypatch.setattr(nonebot, "_driver", driver)

    seen: list[Bot] = []

    def bind(adapter: Adapter, bot: Bot) -> None:
        seen.append(bot)
        # The live adapter registers the Bot after its Telegram handshake.
        # Simulate that point without calling Telegram or running startup hooks.
        adapter.bots[bot.self_id] = bot

    monkeypatch.setattr(Adapter, "setup_webhook", bind)
    monkeypatch.setattr(
        Adapter, "setup_polling", lambda *_: pytest.fail("unexpected polling startup")
    )
    driver.register_adapter(QQAdapter)
    driver.register_adapter(Adapter)
    telegram = driver._adapters[Adapter.get_name()]
    assert isinstance(telegram, Adapter)
    assert telegram.adapter_config.telegram_webhook_url == cfg["TELEGRAM_WEBHOOK_URL"]
    assert [bot.self_id for bot in seen] == ["123"]
    assert seen[0].bot_config.is_webhook
    assert seen[0].secret_token and seen[0].secret_token not in cfg.values()
    assert "/onebot/v11/ws" in {route.path for route in driver.server_app.routes}

    client = TestClient(driver.server_app)
    assert client.post("/telegram").status_code == HTTPStatus.UNAUTHORIZED
    header = "X-Telegram-Bot-Api-Secret-Token"
    assert client.post("/telegram", headers={header: "wrong"}).status_code == (
        HTTPStatus.UNAUTHORIZED
    )
    assert (
        client.post("/telegram", headers={header: seen[0].secret_token}).status_code
        == HTTPStatus.NO_CONTENT
    )


def test_disabled_single_bot_does_not_register_webhook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_MODE", "webhook")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_BOTS", "[]")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_URL", raising=False)
    driver = combine_driver(Driver, HttpxMixin)(Env(), Config(_env_file=None))
    assert isinstance(driver, Driver)
    monkeypatch.setattr(driver, "_adapters", {})
    driver.register_adapter(Adapter)
    assert "/telegram" not in {route.path for route in driver.server_app.routes}


@pytest.mark.parametrize(
    "base_url",
    [
        "",
        "http://hooks.example.com",
        "https://user:synthetic-secret@hooks.example.com",
        "https://127.0.0.1",
        "https://hooks.example.com/private/path",
        "https://hooks.example.com?key=synthetic-secret",
    ],
)
def test_webhook_rejects_invalid_provisioned_origin_without_echo(
    monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_MODE", "webhook")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:synthetic-token")
    monkeypatch.setenv("TELEGRAM_BOTS", "[]")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_URL", base_url)
    driver = combine_driver(Driver, HttpxMixin)(Env(), Config(_env_file=None))
    monkeypatch.setattr(
        Adapter, "setup_webhook", lambda *_: pytest.fail("invalid webhook startup")
    )
    with pytest.raises(ValueError) as error:
        Adapter(driver)
    assert "synthetic-secret" not in str(error.value)
    assert "synthetic-token" not in str(error.value)


def test_single_bot_webhook_mode_does_not_override_legacy_bot_array(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOTS", '[{"token":"234:legacy-synthetic"}]')
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:single-synthetic")
    monkeypatch.setenv("TELEGRAM_BOT_MODE", "webhook")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_URL", "bad-ignored-value")
    seen: list[str] = []
    monkeypatch.setattr(
        Adapter, "setup_polling", lambda _, bot: seen.append(bot.self_id)
    )
    monkeypatch.setattr(
        Adapter, "setup_webhook", lambda *_: pytest.fail("legacy array must win")
    )
    driver = combine_driver(Driver, HttpxMixin)(Env(), Config(_env_file=None))
    Adapter(driver)
    assert seen == ["234"]
