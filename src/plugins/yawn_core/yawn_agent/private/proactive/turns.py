# ruff: noqa: TID252, PLR2004
"""没有新用户消息的三种私聊开场。共用历史和提示词入口，调用方负责授权与投递。"""

from __future__ import annotations

import json
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, Literal

from src.plugins.yawn_core.llm import background_priority
from src.plugins.yawn_core.private_chat_bridge import PrivateTurnRequest, user_turn_lock
from src.plugins.yawn_core.yawn_agent.adapters.qq.private_delivery import send_qq

from ...context.models import now_beijing
from ...group import agent_bridge as bridge
from ...prompts.sections import apply_section
from ...runtime.log import dbg_exc
from .. import history as private_history
from ..prompt import (
    PRIVATE_HANDOFF_NOTICE,
    PRIVATE_HANDOFF_TURN,
    PRIVATE_OFFER_NOTICE,
    PRIVATE_OFFER_TURN,
    PRIVATE_SCHEDULED_NOTICE,
    PRIVATE_SCHEDULED_TURN,
)
from ..schedule import fmt

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..schedule import Firing

Opening = Literal["scheduled", "handoff", "offer"]
OPENING_NOTES = {
    "scheduled": ("private.scheduled_turn", PRIVATE_SCHEDULED_TURN),
    "handoff": ("private.handoff_turn", PRIVATE_HANDOFF_TURN),
    "offer": ("private.offer_turn", PRIVATE_OFFER_TURN),
}
_NOTICES = {
    "scheduled": ("private.scheduled_notice", PRIVATE_SCHEDULED_NOTICE),
    "handoff": ("private.handoff_notice", PRIVATE_HANDOFF_NOTICE),
    "offer": ("private.offer_notice", PRIVATE_OFFER_NOTICE),
}
WAKE_BLOCKED_TOOLS = frozenset(
    {"reminders", "schedules", "group_manage", "group_bridge"}
)


def wake_payload(firing: Firing) -> dict[str, Any]:
    data: dict[str, Any] = {
        "task": firing.content,
        "planned_at": fmt(firing.planned),
        "set_from": {"private": "私聊里", "group": "群里", "webui": "网页上"}.get(
            firing.origin, "私聊里"
        ),
    }
    if firing.title:
        data["title"] = firing.title
    late = int(firing.late.total_seconds() // 60)
    if late >= 5:
        data["late_minutes"] = late
    if firing.last:
        data["last_time"] = True
    return data


def _handoff_payload(handoff: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": handoff.get("id"),
        "group": handoff.get("group_name"),
        "topic": handoff.get("topic"),
        "his_words_in_group": handoff.get("asked") or None,
        "why_private": bridge.REASON_LABELS.get(
            str(handoff.get("reason")), handoff.get("reason")
        ),
    }


def opening_notice(
    kind: Opening, payload: dict[str, Any], *, user_id: int | None
) -> str:
    """QQ 显式绑定本人覆盖。原生 Telegram 传 None，不继承 QQ 或群聊上下文。"""
    section, default = _NOTICES[kind]
    notice = apply_section(
        section, default, user_id=user_id, scoped_only=user_id is None
    )
    data = _handoff_payload(payload) if kind == "handoff" else payload
    return notice + "\n" + json.dumps(data, ensure_ascii=False)


async def run_opening(
    kind: Opening,
    bot: Any,
    user_id: int,
    payload: dict[str, Any],
    *,
    current: Callable[[], bool] | None = None,
) -> str | None:
    from nonebot_plugin_orm import get_session

    from ..agent import _recent_history, handle_private_turn

    notice = opening_notice(kind, payload, user_id=user_id)
    async with get_session() as session:
        history = await _recent_history(session, user_id)
        request = PrivateTurnRequest(
            bot=bot,
            event=None,
            user_id=user_id,
            user_input=notice,
            raw_text="",
            history=[*history, {"role": "user", "content": notice}],
            session=session,
            extra={kind: payload, "opening_current": current},
        )
        # 群里明确要求转私聊的人正在等回复，定时任务和自发提议走后台并发配额。
        with nullcontext() if kind == "handoff" else background_priority():
            return await handle_private_turn(request)


async def _remember(user_id: int, text: str) -> None:
    try:
        await private_history.record_outgoing(user_id, text, now_beijing())
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊开场已发出但入库失败 用户 {user_id}")


async def run_scheduled_turn(
    bot: Any,
    user_id: int,
    firing: Firing,
    current: Callable[[], bool],
) -> str:
    """用户委托的到点代办。原文提醒和重试统一交由调度器处理。"""
    async with user_turn_lock(user_id):
        if not current():
            return "fallback_needed"
        text = await run_opening(
            "scheduled", bot, user_id, wake_payload(firing), current=current
        )
        if text == "":
            return "unconfirmed"
        if text is None:
            return "fallback_needed"
        await _remember(user_id, text)
        return "done"


def _fallback_opening(handoff: dict[str, Any]) -> str:
    topic = str(handoff.get("topic") or "")
    topic = topic if len(topic) <= 30 else topic[:30] + "…"
    return f"来啦~群里说的「{topic}」，我们在这儿接着说吧"


async def open_handoff(bot: Any, user_id: int, handoff: dict[str, Any]) -> bool:
    """群里已答应转到私聊。延时、排队、模型生成后都要服从最新的暂停与撤销。"""
    handoff_id = str(handoff["id"])

    def latest() -> dict[str, Any] | None:
        return next(
            (row for row in bridge.handoffs(user_id) if row.get("id") == handoff_id),
            None,
        )

    def current() -> bool:
        return bridge.can_message_privately(user_id) is None and latest() == handoff

    async with user_turn_lock(user_id):
        row = latest()
        if row is None or row != handoff or row.get("status") != "opening":
            return row is not None and row.get("status") == "opened"
        text: str | None = ""
        if await bridge.is_friend(bot, user_id) and current():
            try:
                text = await run_opening(
                    "handoff", bot, user_id, handoff, current=current
                )
            except Exception:  # noqa: BLE001
                dbg_exc(f"私聊用户 {user_id} 转私聊开场回合出错")
                text = None
        if text is None and current():
            text = _fallback_opening(handoff)
            if await send_qq(bot, user_id, text) != "sent":
                text = ""
        if text:
            await _remember(user_id, text)
        if latest() == handoff:
            result = (
                {"status": "opened", "opened_at": bridge.fmt(now_beijing())}
                if text
                else {"status": "failed"}
            )
            bridge.update_handoff(user_id, handoff_id, **result)
        return bool(text)
