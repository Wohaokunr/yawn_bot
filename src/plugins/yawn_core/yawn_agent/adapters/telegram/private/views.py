# ruff: noqa: TID252
"""Read-only views for the original QQ tools in an enrolled Telegram DM."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_

from src.plugins.yawn_core.checkin_service import CHECKIN_TIMEZONE
from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.private_chat_bridge import private_memory_query
from src.plugins.yawn_core.superuser import is_superuser
from src.plugins.yawn_core.yawn_agent.private import store as private_store
from src.plugins.yawn_core.yawn_agent.private.organizer import list_reminders_for_record
from src.plugins.yawn_core.yawn_agent.private.persona import (
    history_payload,
    scoped_custom_persona,
    scoped_tool_preset_options,
)
from src.plugins.yawn_core.yawn_agent.private.proactive import feedback
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ERROR_NOT_FOUND,
    ERROR_PERMISSION,
    ToolError,
)

from ..web_login import CODE_SECONDS, LOGIN_COMMAND, telegram_space_address
from .agenda import load_telegram_private_agenda
from .profile import (
    TelegramPrivateRecord,
    load_telegram_private_profile,
    read_telegram_private_record,
    telegram_offer_snapshot,
)
from .usage import data_action, scoped_quota

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.plugins.yawn_core.yawn_agent.private.proactive.policy import OfferSettings

    from .history import TelegramTextHistoryKey
    from .personal import PersonalTools

READ_VIEWS = frozenset({
    "my_data", "my_persona", "offers", "bot_status", "reminders", "webui_account",
})
_WEB_LOGIN_GUIDE = re.compile(
    r"(?:请告诉我|请问)?(?:怎么|如何)(?:用\s*(?:TG|Telegram)\s*)?"
    r"登录(?:网页|WebUI|我的空间)[？?。]?",
    re.IGNORECASE,
)

_WEB_ACCOUNT = re.compile(
    r"(?:请|帮我)?(?:查看|查询)(?:我的|本人)(?:网页账号|我的空间账号|空间账号)(?:状态)?[。？?]?"
)
_WEB_SESSIONS = re.compile(
    r"(?:请|帮我)?(?:查看|查询)(?:我的|本人)?网页登录(?:设备|会话|状态)[。？?]?"
)


def _account_action(text: str) -> str | None:
    if _WEB_LOGIN_GUIDE.fullmatch(text):
        return "guide"
    if _WEB_ACCOUNT.fullmatch(text):
        return "view"
    return "sessions" if _WEB_SESSIONS.fullmatch(text) else None


_REMINDER_LIST = re.compile(
    r"(?:请|帮我)?(?:查看|列出)(?:我的|本人)?(?:私聊)?提醒(?:列表)?[。？?]?"
)
_REMINDER_LIMIT = 12
_PERSONA_HISTORY_LIMIT = 5
_PERSONA_HISTORY = re.compile(
    r"(?:请|帮我)?(?:查看|列出)(?:我的|本人)?(?:私聊)?人设(?:修改|变更)?历史[。？?]?"
)


def _offer_settings(personal: PersonalTools) -> OfferSettings | None:
    from .offers import _enabled, load_settings

    if personal.reminders_root() is None or not _enabled():
        return None
    settings = load_settings()
    if (
        settings.enabled
        and settings.user_open(personal.key.actor.storage_user_id) is None
    ):
        return settings
    return None


def permits_view(personal: PersonalTools, name: str) -> bool:  # noqa: PLR0911
    if not personal.enrolled():
        return False
    if name == "bot_status":
        return is_superuser(personal.key.actor.user.platform_id, Platform.TELEGRAM)
    if name == "my_data":
        if data_action(personal) == "chat":
            return personal.retained_turns is not None
        if data_action(personal) == "quota":
            return any((
                personal.tasks_root(), personal.web_scope, personal.may_execute,
            ))
        return any(
            (
                personal.profile_root,
                personal.agenda_root,
                personal.memory_enabled,
                personal.reminders_root(),
                personal.tasks_root(),
            )
        )
    if name == "my_persona":
        return personal.profile_root is not None
    if name == "webui_account":
        return (
            personal.organizer_original
            and _account_action(personal.text) is not None
            and telegram_space_address() is not None
        )
    if name == "reminders":
        return (
            _REMINDER_LIST.fullmatch(personal.text) is not None
            and personal.reminders_root() is not None
        )
    return name == "offers" and _offer_settings(personal) is not None


def available_views(personal: PersonalTools) -> Iterator[tuple[str, str, list[str]]]:
    definitions = (
        ("bot_status", "查看此私聊服务状态和共享进程运行时长。", []),
        (
            "my_data", "只查本 Bot 数据计数、临时会话轮数或个人额度，不导出原文。",
            [data_action(personal)],
        ),
        ("my_persona", "查看本 Bot 的私聊人设或内置模板。", ["view", "options"]),
        ("offers", "查看私聊主动提议设置或次数，不返回原话。", ["status", "history"]),
        (
            "webui_account", "只查本人此 Bot 网页登录说明或会话数，不读取凭证或设备。",
            [_account_action(personal.text) or "guide"],
        ),
        ("reminders", "只查本人此 Bot 的待发提醒标题及时间，不返回正文。", ["list"]),
    )
    for name, description, actions in definitions:
        if permits_view(personal, name):
            exposed = (
                [*actions, "history"]
                if name == "my_persona" and _allows_persona_history(personal)
                else actions
            )
            yield name, description, exposed


def _unavailable() -> ToolError:
    return ToolError("当前私聊没有可读取的这项记录。", code=ERROR_NOT_FOUND)


def _allows_persona_history(personal: PersonalTools) -> bool:
    return (
        personal.organizer_original
        and _PERSONA_HISTORY.fullmatch(personal.text) is not None
    )


def _persona_history(raw: dict[str, Any]) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for entry in history_payload(raw):
        action, at = entry["action"], entry["at"]
        if action not in ("preset", "reset") or not isinstance(at, str):
            continue
        try:
            stamp = datetime.fromisoformat(at).isoformat(timespec="seconds")
        except ValueError:
            continue
        history.append({"action": action, "at": stamp})
        if len(history) == _PERSONA_HISTORY_LIMIT:
            break
    return history


def _persona(root: Path, key: TelegramTextHistoryKey, action: str) -> dict[str, Any]:
    if action == "options":
        return scoped_tool_preset_options()
    profile = load_telegram_private_profile(root, key)
    if profile is None:
        raise _unavailable()
    if action == "history":
        return {"history": _persona_history(profile.persona)}
    if (persona := scoped_custom_persona(profile.persona)) is None:
        return {"source": "未启用个人私聊人设", "can_edit": False}
    return {
        "source": persona.label,
        "name": persona.card.name,
        "self_name": persona.card.self_name,
        "speaking_style": persona.card.speaking_style,
        "can_edit": False,
    }


def _organizer_counts(root: Path, key: TelegramTextHistoryKey) -> dict[str, int]:
    # Project just the authorized sections into QQ's original counting function.
    # An unavailable record is not a known zero; don't enumerate adjacent scopes.
    sections = {}
    for name, kind in (
        ("notes", TelegramPrivateRecord.ORGANIZER_NOTES),
        ("moods", TelegramPrivateRecord.MOODS),
        ("countdowns", TelegramPrivateRecord.COUNTDOWNS),
    ):
        current = read_telegram_private_record(root, key, kind)
        if current is not None and isinstance(current.get(name), list):
            sections[name] = current[name]
    totals = private_store.counts(sections)
    return {name: totals[name] for name in sections}


def _file_counts(personal: PersonalTools) -> dict[str, int]:
    result: dict[str, int] = {}
    if personal.profile_root is not None:
        profile = load_telegram_private_profile(personal.profile_root, personal.key)
        if profile is not None:
            result["profiles"] = 1
        if personal.organizer_original:
            result.update(_organizer_counts(personal.profile_root, personal.key))
    if personal.organizer_original and (tasks := personal.tasks_root()) is not None:
        record = read_telegram_private_record(
            tasks, personal.key, TelegramPrivateRecord.TASKS,
        )
        if (
            record is not None and isinstance(record.get("tasks"), list)
            and personal.tasks_root() == tasks
        ):
            result["tasks"] = len(record["tasks"])
    if personal.agenda_root is not None:
        agenda = load_telegram_private_agenda(personal.agenda_root, personal.key)
        if agenda is not None:
            result["todos"] = sum(item.kind == "task" for item in agenda)
            result["agenda_reminders"] = sum(item.kind == "reminder" for item in agenda)
    if (root := personal.reminders_root()) is not None:
        record = read_telegram_private_record(
            root, personal.key, TelegramPrivateRecord.REMINDERS
        )
        if (
            record is not None
            and isinstance(record.get("reminders"), list)
            and root == personal.reminders_root()
        ):
            result["reminders"] = len(record["reminders"])
    return result


async def _data(
    personal: PersonalTools, db: AsyncSession, now: datetime
) -> dict[str, Any]:
    from src.plugins.yawn_core.yawn_agent.memory.account_binding import (
        personal_fact_scope,
    )

    task_root = personal.tasks_root()
    counts = await asyncio.to_thread(_file_counts, personal)
    if personal.memory_enabled:
        # Count only Agent facts shared with this Bot. Neither text bodies nor
        # entries from local /记住, QQ, groups or a superseded mapping are read.
        query = (
            private_memory_query(
                personal.key.actor.storage_user_id,
                memory_scope=personal_fact_scope(personal.key.bot_id),
            )
            .with_only_columns(func.count(AgentMemory.id))
            .where(or_(AgentMemory.expires_at.is_(None), AgentMemory.expires_at >= now))
        )
        counts["explicit_agent_memories"] = int(await db.scalar(query) or 0)
    if task_root != personal.tasks_root():
        raise _unavailable()
    if not counts:
        raise _unavailable()
    return {"scope": "当前 Telegram 私聊中可读取的数据", "stored": counts}


def _web_view(personal: PersonalTools, args: dict[str, Any]) -> dict[str, Any]:
    from ..web_account import account_view

    action = _account_action(personal.text)
    if not action or args != {"action": action}:
        raise _unavailable()
    if action != "guide":
        return account_view(personal.key, action)
    if (address := telegram_space_address()) is None:
        raise _unavailable()
    return {
        "step": "telegram_one_time_code",
        "login_url": address,
        "next": (
            f"请本人在与本 Bot 的 Telegram 私聊中发送 {LOGIN_COMMAND}，"
            "然后在该页面输入系统私发的一次性码。"
        ),
        "code_valid_seconds": CODE_SECONDS,
        "note": "不要把密码或登录码发给 Agent，也不要转发。",
    }


async def _my_data(
    personal: PersonalTools, db: AsyncSession, args: dict[str, Any], now: datetime,
) -> dict[str, Any]:
    action = data_action(personal)
    if args != {"action": action}:
        raise _unavailable()
    if action == "chat" and personal.retained_turns is not None:
        return {
            "retained_turns": personal.retained_turns(),
            "scope": "仅当前 Bot 临时上下文中仍保留的已送达轮次，不是历史总数。",
        }
    if action == "quota":
        return await scoped_quota(personal, now)
    if action == "summary":
        if now.tzinfo is not None:
            now = now.astimezone(CHECKIN_TIMEZONE).replace(tzinfo=None)
        return await _data(personal, db, now)
    raise _unavailable()


async def read_view(
    personal: PersonalTools,
    db: AsyncSession,
    name: str,
    args: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    if not permits_view(personal, name):
        raise ToolError("当前私聊未获准。", code=ERROR_PERMISSION)
    if name == "my_data":
        return await _my_data(personal, db, args, now)
    if now.tzinfo is not None:
        now = now.astimezone(CHECKIN_TIMEZONE).replace(tzinfo=None)
    if name == "bot_status" and not args:
        from src.plugins.yawn_core.yawn_agent.private.services import bot_uptime

        return {
            "platform": "telegram",
            "private_agent": "active",
            "process_uptime": bot_uptime(),
        }
    if (
        name == "my_persona"
        and (
            args in ({"action": "view"}, {"action": "options"})
            or (args == {"action": "history"} and _allows_persona_history(personal))
        )
        and personal.profile_root is not None
    ):
        return await asyncio.to_thread(
            _persona, personal.profile_root, personal.key, args["action"],
        )
    if name == "reminders" and args == {"action": "list"}:
        return await _reminders(personal)
    if name == "webui_account":
        return _web_view(personal, args)
    if name == "offers" and args in ({"action": "status"}, {"action": "history"}):
        return await _offers(personal, args["action"], now)
    raise _unavailable()


async def _reminders(personal: PersonalTools) -> dict[str, Any]:
    root = personal.reminders_root()
    if root is None:
        raise _unavailable()
    result = await asyncio.to_thread(scoped_reminder_titles, root, personal.key)
    if root != personal.reminders_root():
        raise _unavailable()
    return result


def scoped_reminder_titles(root: Path, key: TelegramTextHistoryKey) -> dict[str, Any]:
    """Use the original reminder projection for an already bound private scope."""
    record = read_telegram_private_record(root, key, TelegramPrivateRecord.REMINDERS)
    if record is None or not isinstance(record.get("reminders"), list):
        record = {"reminders": []}
    result = list_reminders_for_record(record)
    titles = {
        item["id"]: str(item.get("title") or "提醒")[:40]
        for item in record["reminders"]
    }
    return {
        "total": result["total"],
        "reminders": [
            {
                "id": row["id"],
                "title": titles[row["id"]],
                "due": row.get("due"),
            }
            for row in result["reminders"][:_REMINDER_LIMIT]
        ],
    }


async def _offers(
    personal: PersonalTools, action: str, now: datetime
) -> dict[str, Any]:
    root = personal.reminders_root()
    settings = _offer_settings(personal)
    if root is None or settings is None:
        raise _unavailable()
    record = await asyncio.to_thread(
        telegram_offer_snapshot, root, personal.profile_root, personal.key,
    )
    if (
        record is None
        or root != personal.reminders_root()
        or settings != _offer_settings(personal)
    ):
        raise _unavailable()
    feedback.expire_pending(record, now, settings)
    if action == "history":
        return {"stats": feedback.stats(record)}
    prefs = feedback.prefs_view(record, settings, now)
    if not prefs["proactive"]:
        prefs["on"] = False
    return {"settings": {k: prefs[k] for k in ("on", "own_choice", "every_hours")}}
