"""Offline regressions at the real NoneBot startup and Telegram/HTTPX log boundaries."""

import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

_ROOT = Path(__file__).resolve().parents[1]
_NETWORK_GUARD = """
import socket
import sys
network_attempts = []
def audit(event, args):
    inet = event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6)
    if inet or event in {"socket.connect", "socket.bind", "socket.getaddrinfo"}:
        network_attempts.append(event)
        raise AssertionError("unexpected network: " + event)
sys.addaudithook(audit)
"""
_SETTINGS = (
    "LOG_LEVEL=DEBUG\n"
    "DRIVER=~fastapi+~httpx\n"
    'TELEGRAM_BOTS=[{"token":"12345:startupTokenCanary"}]\n'
    "TELEGRAM_PROXY=http://user:startupProxyCanary@proxy.invalid:8080\n"
    "TELEGRAM_WEBHOOK_URL=https://startup-webhook-canary.invalid\n"
)


def _offline_run(tmp_path: Path, code: str) -> str:
    (tmp_path / ".env").write_text(_SETTINGS, encoding="utf-8")
    # The child must never pick up the real project's .env, credentials or proxies.
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    env.update(PYTHONPATH=str(_ROOT), PYTHONIOENCODING="utf-8")
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            _NETWORK_GUARD + dedent(code) + "\nassert not network_attempts",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    output = child.stdout + child.stderr
    assert child.returncode == 0, output
    return output


def test_launcher_protects_real_debug_initialization(tmp_path: Path) -> None:
    output = _offline_run(
        tmp_path,
        """
        import nonebot
        from unittest.mock import patch
        import bot

        with (
            patch.object(nonebot, "run") as run,
            patch.object(nonebot, "load_builtin_plugins"),
            patch.object(nonebot, "load_from_toml"),
        ):
            bot.main()
        run.assert_called_once()
        settings = nonebot.get_driver().config.model_dump()
        assert settings["telegram_bots"][0]["token"].endswith("startupTokenCanary")
        assert "startupProxyCanary" in settings["telegram_proxy"]
        assert "startup-webhook-canary" in settings["telegram_webhook_url"]
        nonebot.logger.debug("Useful application DEBUG diagnostic")
        """,
    )
    assert "Useful application DEBUG diagnostic" in output
    assert "Loaded Config:" not in output
    for secret in (
        "startupTokenCanary",
        "startupProxyCanary",
        "startup-webhook-canary",
    ):
        assert secret not in output


def test_real_adapter_and_httpx_logging_with_offline_transports(tmp_path: Path) -> None:
    output = _offline_run(
        tmp_path,
        """
        import asyncio
        import logging
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        import httpx
        import nonebot
        from nonebot.adapters.telegram.adapter import Adapter, log
        from nonebot.drivers import Response
        from src.yawn_log_guard import install_safe_logging

        logging.basicConfig(level=logging.INFO)
        install_safe_logging()
        install_safe_logging()
        nonebot.init()

        async def exercise_adapter():
            bot = SimpleNamespace(
                self_id="12345",
                bot_config=SimpleNamespace(
                    api_server="https://offline.invalid/", token="12345:offlineToken",
                ),
            )
            result = Response(200, content=b'{"result":true}')
            fake = SimpleNamespace(
                adapter_config=SimpleNamespace(proxy=None),
                request=AsyncMock(return_value=result),
                _Adapter__bot_pre_setup=AsyncMock(side_effect=ValueError("rawErrorCanary")),
            )
            assert await Adapter._call_api(
                fake, bot, "send_message", text="rawBodyCanary",
            )
            fake.request.assert_awaited_once()
            try:
                await Adapter.poll(fake, bot)
            except ValueError as exc:
                assert str(exc) == "rawErrorCanary"
            else:
                raise AssertionError("expected our synthetic polling setup failure")
            log("INFO", "Start poll")
        asyncio.run(exercise_adapter())

        transport = httpx.MockTransport(lambda _: httpx.Response(200))
        with httpx.Client(transport=transport, trust_env=False) as client:
            client.get("https://offline.invalid/bot12345:httpLogCanary/getMe")
            client.get("https://offline.invalid/ordinary-health-check")
        """,
    )
    assert "Start poll" in output
    assert "ordinary-health-check" in output
    for secret in ("rawBodyCanary", "rawErrorCanary", "httpLogCanary"):
        assert secret not in output


def test_connection_errors_reach_traceback_without_upstream_details(
    tmp_path: Path,
) -> None:
    output = _offline_run(
        tmp_path,
        """
        import asyncio
        import traceback
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        from nonebot.adapters.telegram import Adapter as Upstream
        from nonebot.adapters.telegram.exception import ActionFailed, NetworkError
        from nonebot.drivers import Response
        from src.yawn_log_guard import install_safe_logging
        from src.yawn_telegram_adapter import Adapter

        install_safe_logging()

        async def exercise():
            adapter = object.__new__(Adapter)
            adapter.adapter_config = SimpleNamespace(proxy=None)
            bot = SimpleNamespace(
                bot_config=SimpleNamespace(
                    api_server="https://offline.invalid/",
                    token="12345:runtimeTokenCanary",
                )
            )
            rejection_body = b'{"description":"remoteBodyCanary"}'
            cases = (
                ("get_me", OSError("runtimeProxyCanary"),
                 NetworkError, "transport_error"),
                ("set_webhook", Response(503, content=b"remoteBodyCanary"),
                 NetworkError, "upstream_error"),
                ("get_updates", Response(409, content=rejection_body),
                 NetworkError, "polling_conflict"),
                ("delete_webhook", Response(401, content=rejection_body),
                 ActionFailed, "credentials_rejected"),
                ("get_me", Response(200, content=b'{"remoteBodyCanary":true}'),
                 NetworkError, "upstream_error"),
            )
            for api, result, error_type, expected_diagnosis in cases:
                mock = (AsyncMock(side_effect=result) if isinstance(result, Exception)
                        else AsyncMock(return_value=result))
                with patch.object(Upstream, "request", mock):
                    try:
                        await adapter._call_api(bot, api)
                    except error_type as error:
                        assert error.__cause__ is None
                        assert error.__context__ is None
                        traceback.print_exception(error)
                    else:
                        raise AssertionError("expected connection failure")
                assert adapter.last_connection_error == expected_diagnosis

            good = AsyncMock(return_value=Response(200, content=b'{"result":true}'))
            with patch.object(Upstream, "request", good):
                assert await adapter._call_api(bot, "set_webhook")
            cancelled = AsyncMock(side_effect=asyncio.CancelledError)
            with patch.object(Upstream, "request", cancelled):
                try:
                    await adapter._call_api(bot, "get_updates")
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError("expected cancellation")
            assert adapter.last_connection_error == "upstream_error"
            rejected = b'{"description":"ordinary send rejection"}'
            response = Response(400, content=rejected)
            with patch.object(Upstream, "request", AsyncMock(return_value=response)):
                try:
                    await adapter._call_api(bot, "send_message", text="offline")
                except ActionFailed as error:
                    assert error.description == "ordinary send rejection"
                else:
                    raise AssertionError("expected send failure")

        asyncio.run(exercise())
        """,
    )
    for secret in ("runtimeTokenCanary", "runtimeProxyCanary", "remoteBodyCanary"):
        assert secret not in output
    assert "Telegram connection request rejected" in output
    assert "Invalid Telegram connection response" in output


def test_native_startup_validation_does_not_print_invalid_input(tmp_path: Path) -> None:
    output = _offline_run(
        tmp_path,
        r"""
        import traceback
        from pathlib import Path
        from unittest.mock import patch

        import nonebot
        import bot

        # Invalid native dotenv value reaches upstream AdapterConfig before setup.
        path = Path(".env")
        path.write_text(
            'LOG_LEVEL=DEBUG\nDRIVER=~fastapi+~httpx\n'
            'TELEGRAM_BOTS=[{"token":{"invalid":"nativeConfigCanary"}}]\n',
            encoding="utf-8",
        )
        with patch.object(nonebot, "run") as run:
            try:
                bot.main()
            except ValueError as error:
                assert error.__cause__ is None and error.__context__ is None
                traceback.print_exception(error)
            else:
                raise AssertionError("expected startup configuration rejection")
            run.assert_not_called()
        """,
    )
    assert "Telegram 启动配置无效" in output
    assert "nativeConfigCanary" not in output
