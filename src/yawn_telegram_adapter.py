"""Telegram 单 Bot 配置与 Bot API 长轮询兼容。"""

import re

from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.adapters.telegram.config import BotConfig
from nonebot.drivers import DEFAULT_TIMEOUT, HTTPClientMixin, Request, Response, Timeout
from pydantic import BaseModel, ConfigDict, SecretStr


class TelegramConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    telegram_bot_token: SecretStr = SecretStr("")


_TOKEN_FORMAT = re.compile(r"[1-9][0-9]*:[A-Za-z0-9_-]+")


class Adapter(TelegramAdapter):
    def setup(self) -> None:
        # 保留已上线部署的上游数组配置；只在未使用数组时应用单 Bot 简写。
        if not self.adapter_config.telegram_bots:
            settings = TelegramConfig.model_validate(self.config.model_dump())
            token = settings.telegram_bot_token.get_secret_value().strip()
            if token:
                if not _TOKEN_FORMAT.fullmatch(token):
                    msg = "TELEGRAM_BOT_TOKEN 格式无效，请检查本机配置"
                    raise ValueError(msg)
                self.adapter_config.telegram_bots = [BotConfig(token=token)]

        if self.adapter_config.telegram_bots and not isinstance(
            self.driver, HTTPClientMixin
        ):
            msg = "启用 Telegram 需要 HTTP 客户端驱动：在 DRIVER 中追加 +~httpx"
            raise ValueError(msg)
        super().setup()

    async def request(self, setup: Request) -> Response:
        # 适配器 b20 请求服务端等待 30 秒，NoneBot 默认读超时也是 30 秒。
        if setup.url.path.endswith("/getUpdates") and isinstance(setup.json, dict):
            server_timeout = str(setup.json.get("timeout", ""))
            if server_timeout.isascii() and server_timeout.isdecimal():
                seconds = int(server_timeout)
                setup.timeout = Timeout(
                    total=DEFAULT_TIMEOUT.total,
                    connect=DEFAULT_TIMEOUT.connect,
                    read=max(30, seconds + 5),
                    close=DEFAULT_TIMEOUT.close,
                )
        return await super().request(setup)
