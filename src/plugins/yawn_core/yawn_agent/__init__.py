# ruff: noqa: TID252
"""Yawn Agent 子插件入口。平台监听器由适配器显式挂载。"""

from nonebot.plugin import PluginMetadata

from ..command_catalog import PluginCommandGroup, register_command_group
from .adapters.registry import ADAPTERS
from .command_definitions import COMMAND_DEFINITIONS
from .private import jobs  # noqa: F401 - 注册私聊调度
from .prompts import (
    capture,
    persona_library,  # noqa: F401 - 启动时读取人设库
)
from .schedule import runner  # noqa: F401 - 注册群任务调度

capture.install()
for adapter in ADAPTERS:
    adapter.install()


COMMAND_GROUP = register_command_group(
    PluginCommandGroup(
        plugin_id="yawn_agent",
        display_name="群聊 Agent",
        entrypoint="群聊Agent",
        help_section="agent",
        commands=COMMAND_DEFINITIONS,
    )
)

__plugin_meta__ = PluginMetadata(
    name="群聊 Agent",
    description="支持 QQ 和 Telegram 的群聊与私聊 Agent",
    usage="/群聊Agent 开启或查看状态；/Agent设置；/Agent记忆；/Agent清理",
    extra={"command_group": COMMAND_GROUP},
)
