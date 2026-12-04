"""双平台启用配置与适配器注册，可在没有真实令牌时离线验证。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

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
