"""启动入口与插件共用的部署选择。此处不得导入业务插件或注册 matcher。"""

from __future__ import annotations

import json
import os
from functools import cache
from typing import Literal

from nonebot import get_plugin_config
from pydantic import BaseModel

ADAPTER_PLATFORMS = {
    "nonebot.adapters.onebot.v11": "qq",
    "src.yawn_telegram_adapter": "telegram",
}
GAME_PACKS = {"werewolf": "狼人杀", "rpg": "跑团"}


class Deployment(BaseModel, frozen=True):
    yawn_platforms: Literal["auto", "qq", "telegram", "both"] = "auto"
    # 旧部署没有这两项，维持已有的游戏能力。
    yawn_game_werewolf: bool = True
    yawn_game_rpg: bool = True

    def accepts_adapter(self, module: str) -> bool:
        platform = ADAPTER_PLATFORMS.get(module)
        return platform is None or self.yawn_platforms in ("auto", "both", platform)

    def includes_game(self, kind: str) -> bool:
        return kind in GAME_PACKS and getattr(self, f"yawn_game_{kind}")


def configure_telegram(settings: dict[str, object]) -> None:
    """本地启动时仅把 Telegram 业务配置传给读取进程环境的原生处理器。"""
    managed = []
    for name, value in settings.items():
        key = name.upper()
        if not (
            key.startswith(("TELEGRAM_GROUP_AGENT_", "YAWN_TELEGRAM_PRIVATE_"))
            or key == "TELEGRAM_GROUP_MANAGE"
        ):
            continue
        if key in os.environ or value is None:
            continue
        os.environ[key] = value if isinstance(value, str) else json.dumps(value)
        managed.append(key)
    if managed:
        existing = os.environ.get("YAWNBOT_DOTENV_KEYS")
        if existing:
            managed.append(existing)
        os.environ["YAWNBOT_DOTENV_KEYS"] = ",".join(managed)


@cache
def deployment() -> Deployment:
    """配置文件的在线编辑仅影响下次启动，运行中的状态以本次启动为准。"""
    return get_plugin_config(Deployment)
