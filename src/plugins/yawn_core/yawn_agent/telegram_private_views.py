"""Read-only views for the original QQ tools in an enrolled Telegram DM."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_

from src.plugins.yawn_core.checkin_service import CHECKIN_TIMEZONE
from src.plugins.yawn_core.data_models.agent_memory import AgentMemory
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.private_chat_bridge import private_memory_query
from src.plugins.yawn_core.superuser import is_superuser

from . import private_offers
from .private_organizer import list_reminders_for_record
from .private_persona import scoped_custom_persona
from .telegram_private_agenda import load_telegram_private_agenda
from .telegram_private_profile import (
    TelegramPrivateRecord,
    load_telegram_private_profile,
    read_telegram_private_record,
)
from .telegram_web_login import CODE_SECONDS, LOGIN_COMMAND, telegram_space_address
from .tool_args import ERROR_NOT_FOUND, ERROR_PERMISSION, ToolError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession

    from .private_offer_policy import OfferSettings
    from .telegram_private_history import TelegramTextHistoryKey
    from .telegram_private_personal import PersonalTools

READ_VIEWS = frozenset({
    "my_data", "my_persona", "offers", "bot_status", "reminders", "webui_account",
})
_WEB_LOGIN_GUIDE = re.compile(
    r"(?:请告诉我|请问)?(?:怎么|如何)(?:用\s*(?:TG|Telegram)\s*)?"
    r"登录(?:网页|WebUI|我的空间)[？?。]?",
    re.IGNORECASE,
)

_REMINDER_LIST = re.compile(
    r"(?:请|帮我)?(?:查看|列出)(?:我的|本人)?(?:私聊)?提醒(?:列表)?[。？?]?"
)
_REMINDER_LIMIT = 12


def _offer_settings(personal: PersonalTools) -> OfferSettings | None:
    from .telegram_private_offers import _enabled, load_settings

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
        return any(
            (
                personal.profile_root,
                personal.agenda_root,
                personal.memory_enabled,
                personal.reminders_root(),
            )
        )
    if name == "my_persona":
        return personal.profile_root is not None
    if name == "webui_account":
        return (
            personal.organizer_original
            and _WEB_LOGIN_GUIDE.fullmatch(personal.text) is not None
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
        ("my_data", "只看本 Bot 私聊的数据类别和条数，不导出原文。", ["summary"]),
        ("my_persona", "查看本人在本 Bot 的私聊人设，不改设置。", ["view"]),
        ("offers", "查看私聊主动提议设置或次数，不返回原话。", ["status", "history"]),
        ("webui_account", "只提供已配置的网页登录说明，不生成登录码。", ["guide"]),
        ("reminders", "只查本人此 Bot 的待发提醒标题及时间，不返回正文。", ["list"]),
    )
    for name, description, actions in definitions:
        if permits_view(personal, name):
            yield name, description, actions


def _unavailable() -> ToolError:
    return ToolError("当前私聊没有可读取的这项记录。", code=ERROR_NOT_FOUND)


def _persona(root: Path, key: TelegramTextHistoryKey) -> dict[str, Any]:
    profile = load_telegram_private_profile(root, key)
    if profile is None:
        raise _unavailable()
    if (persona := scoped_custom_persona(profile.persona)) is None:
        return {"source": "未启用个人私聊人设", "can_edit": False}
    return {
        "source": persona.label,
        "name": persona.card.name,
        "self_name": persona.card.self_name,
        "speaking_style": persona.card.speaking_style,
        "can_edit": False,
    }


def _file_counts(personal: PersonalTools) -> dict[str, int]:
    result: dict[str, int] = {}
    if personal.profile_root is not None:
        profile = load_telegram_private_profile(personal.profile_root, personal.key)
        if profile is not None:
            result["profiles"] = 1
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
    from .telegram_private_personal import personal_fact_scope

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
    if not counts:
        raise _unavailable()
    return {"scope": "当前 Telegram 私聊中可读取的数据", "stored": counts}


async def read_view(
    personal: PersonalTools,
    db: AsyncSession,
    name: str,
    args: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    if not permits_view(personal, name):
        raise ToolError("当前私聊未获准。", code=ERROR_PERMISSION)
    if now.tzinfo is not None:
        now = now.astimezone(CHECKIN_TIMEZONE).replace(tzinfo=None)
    if name == "bot_status" and not args:
        from .private_services import bot_uptime

        return {
            "platform": "telegram",
            "private_agent": "active",
            "process_uptime": bot_uptime(),
        }
    if (
        name == "my_persona"
        and args == {"action": "view"}
        and personal.profile_root is not None
    ):
        return await asyncio.to_thread(_persona, personal.profile_root, personal.key)
    if name == "my_data" and args == {"action": "summary"}:
        return await _data(personal, db, now)
    if name == "reminders" and args == {"action": "list"}:
        return await _reminders(personal)
    if name == "webui_account" and args == {"action": "guide"}:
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
    if name == "offers" and args in ({"action": "status"}, {"action": "history"}):
        return await _offers(personal, args["action"], now)
    raise _unavailable()


async def _reminders(personal: PersonalTools) -> dict[str, Any]:
    root = personal.reminders_root()
    if root is None:
        raise _unavailable()
    record = await asyncio.to_thread(
        read_telegram_private_record,
        root,
        personal.key,
        TelegramPrivateRecord.REMINDERS,
    )
    if root != personal.reminders_root():
        raise _unavailable()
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
        read_telegram_private_record,
        root,
        personal.key,
        TelegramPrivateRecord.REMINDERS,
    )
    if (
        record is None
        or not isinstance(record.get("reminders"), list)
        or root != personal.reminders_root()
        or settings != _offer_settings(personal)
    ):
        raise _unavailable()
    if action == "history":
        return {"stats": private_offers.stats(record)}
    prefs = private_offers.prefs_view(record, settings, now)
    return {"settings": {k: prefs[k] for k in ("on", "own_choice", "every_hours")}}
