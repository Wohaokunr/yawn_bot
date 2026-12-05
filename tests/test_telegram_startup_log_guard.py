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
