"""只给仍使用 QQ 号和 OneBot API 的后台业务选择 QQ Bot。"""

import nonebot
from nonebot.adapters.onebot.v11 import Bot


def get_qq_bots() -> dict[str, Bot]:
    return {
        self_id: bot
        for self_id, bot in nonebot.get_bots().items()
        if isinstance(bot, Bot)
    }


def get_qq_bot() -> Bot:
    for bot in get_qq_bots().values():
        return bot
    msg = "There are no QQ bots to get."
    raise ValueError(msg)
