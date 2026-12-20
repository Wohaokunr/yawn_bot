import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Literal

from nonebot import get_driver, logger
from sqlalchemy import event

from src.yawn_runtime import GAME_PACKS, deployment

from . import (
    affinity_commands,
    ai_chat,
    checkin,
    command_catalog,
    event_log,
    friend_approve,
    game_command_routing,
    game_registry,
    health,
    help_panel,
    metrics,
    panel,
    permission,
    presence,
    reminder,
    replay,
    replay_commands,
    telegram_group,
    telegram_private,
    telegram_reminder,
    webui_account_commands,
)
from .command_catalog import unregister_command_group

__all__ = [
    "SubPluginLoadStatus",
    "affinity_commands",
    "ai_chat",
    "checkin",
    "command_catalog",
    "event_log",
    "friend_approve",
    "game_command_routing",
    "game_registry",
    "get_sub_plugin_load_report",
    "health",
    "help_panel",
    "loaded_sub_plugin",
    "metrics",
    "panel",
    "permission",
    "presence",
    "reminder",
    "replay",
    "replay_commands",
    "telegram_group",
    "telegram_private",
    "telegram_reminder",
    "webui",
    "webui_account_commands",
]


SubPluginLoadState = Literal["loaded", "disabled", "missing", "failed"]


@dataclass(frozen=True, slots=True)
class SubPluginLoadStatus:
    """一次可选子插件加载尝试的结果。"""

    module_name: str
    label: str
    state: SubPluginLoadState
    detail: str | None = None


_SUB_PLUGIN_SPECS = (
    *((f"yawn_{key}", label) for key, label in GAME_PACKS.items()),
    ("yawn_fanqie", "番茄小说"),
    ("yawn_agent", "群聊 Agent"),
)
_SUB_PLUGIN_LOAD_REPORT: tuple[SubPluginLoadStatus, ...] = ()


@get_driver().on_startup
async def _enable_sqlite_wal() -> None:
    """启用 SQLite WAL 模式，提升并发读写性能。"""
    try:
        import nonebot_plugin_orm

        for eng in nonebot_plugin_orm._engines.values():
            if "sqlite" in str(eng.url):

                @event.listens_for(eng.sync_engine, "connect")
                def _set_sqlite_pragma(dbapi_conn, _record):  # noqa: ANN001
                    cursor = dbapi_conn.cursor()
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA busy_timeout=30000")
                    cursor.close()

                logger.debug("SQLite WAL 模式已启用")
    except Exception:  # noqa: BLE001
        logger.warning("启用 SQLite WAL 模式失败，使用默认配置")


def _load_sub_plugins(
    *,
    load_plugin: Callable[[str], object | None] | None = None,
    package_dir: Path | None = None,
) -> tuple[SubPluginLoadStatus, ...]:
    """加载可选业务子插件；子插件缺失或加载失败不影响 yawn_core。"""
    import nonebot

    runtime_load = load_plugin is None
    package_dir = package_dir or Path(__file__).parent
    load_plugin = load_plugin or nonebot.load_plugin
    report: list[SubPluginLoadStatus] = []

    # 用 __name__ 推导模块路径：nonebot 以 CWD 相对路径注册插件
    # （如 src.plugins.yawn_core），硬编码包名会找不到模块。
    # 子插件逐个隔离加载，某个目录缺失或导入失败不能阻断其他玩法。
    for dirname, label in _SUB_PLUGIN_SPECS:
        module_name = f"{__name__}.{dirname}"
        if not (package_dir / dirname).is_dir():
            if runtime_load:
                unregister_command_group(dirname)
            report.append(
                SubPluginLoadStatus(module_name, label, "missing", "目录不存在")
            )
            continue
        kind = dirname.removeprefix("yawn_")
        if kind in GAME_PACKS and (
            deployment().yawn_platforms == "telegram"
            or not deployment().includes_game(kind)
        ):
            report.append(SubPluginLoadStatus(module_name, label, "disabled"))
            continue
        try:
            plugin = load_plugin(module_name)
        except Exception as exc:  # noqa: BLE001
            if runtime_load:
                unregister_command_group(dirname)
            detail = f"{type(exc).__name__}: {exc}"
            report.append(SubPluginLoadStatus(module_name, label, "failed", detail))
            logger.warning(f"{label}子插件加载失败，已跳过：{detail}", exc_info=True)
            continue
        if plugin is None:
            if runtime_load:
                unregister_command_group(dirname)
            detail = "NoneBot 未返回已注册插件"
            report.append(SubPluginLoadStatus(module_name, label, "failed", detail))
            logger.warning(f"{label}子插件未能注册，已跳过：{detail}")
            continue
        report.append(SubPluginLoadStatus(module_name, label, "loaded"))

    return tuple(report)


def get_sub_plugin_load_report() -> tuple[SubPluginLoadStatus, ...]:
    """返回启动时记录的子插件加载报告，供诊断面板和健康检查使用。"""

    return _SUB_PLUGIN_LOAD_REPORT


def loaded_sub_plugin(kind: str) -> ModuleType | None:
    """只返回已注册实例，读取状态不能触发插件加载。"""
    path = f"{__package__}.yawn_{kind}"
    if any(item.module_name == path and item.state == "loaded"
           for item in get_sub_plugin_load_report()):
        return sys.modules.get(path)
    return None


@get_driver().on_startup
async def _report_sub_plugin_status() -> None:
    """在启动日志中汇总可选子插件状态，避免失败只表现为功能缺失。"""

    loaded = [item.label for item in _SUB_PLUGIN_LOAD_REPORT if item.state == "loaded"]
    disabled = [
        item.label for item in _SUB_PLUGIN_LOAD_REPORT if item.state == "disabled"
    ]
    missing = [
        item.label for item in _SUB_PLUGIN_LOAD_REPORT if item.state == "missing"
    ]
    failed = [item.label for item in _SUB_PLUGIN_LOAD_REPORT if item.state == "failed"]
    details = [
        f"{item.label}（{item.detail}）"
        for item in _SUB_PLUGIN_LOAD_REPORT
        if item.state == "failed" and item.detail
    ]
    summary = (
        f"已加载={','.join(loaded) or '无'}；"
        f"停用={','.join(disabled) or '无'}；"
        f"缺失={','.join(missing) or '无'}；"
        f"失败={','.join(failed) or '无'}"
    )
    if failed:
        logger.error(f"yawn_core 子插件启动报告：{summary}。详情：{'；'.join(details)}")
    else:
        logger.info(f"yawn_core 子插件启动报告：{summary}")


_SUB_PLUGIN_LOAD_REPORT = _load_sub_plugins()
for _kind in GAME_PACKS:
    if not game_registry.game_loaded(_kind):
        permission.FEATURE_REGISTRY.pop(_kind, None)
if any(map(game_registry.game_loaded, GAME_PACKS)):
    game_command_routing.register_no_active_game_matchers()
health.install_healthcheck(get_sub_plugin_load_report)

# WebUI 需要读取上面的子插件加载报告，因此在核心初始化完成后注册。
from . import webui as webui
