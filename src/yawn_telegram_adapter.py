"""为 Telegram Bot API 长轮询保留响应传输时间。"""

from nonebot.adapters.telegram import Adapter as TelegramAdapter
from nonebot.drivers import DEFAULT_TIMEOUT, Request, Response, Timeout


class Adapter(TelegramAdapter):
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
