# ruff: noqa: TID252
"""QQ 私聊后台消息的会话定位、最近活动和已送达历史。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from ...data_models.chat_message import ChatMessage
from ...data_models.chat_session import ChatSession

if TYPE_CHECKING:
    from datetime import datetime


async def latest_session_id(session: Any, user_id: int) -> int | None:
    return await session.scalar(
        select(ChatSession.id)
        .where(
            ChatSession.user_id == user_id,
            ChatSession.group_id.is_(None),
            ChatSession.is_deleted.is_(False),
        )
        .order_by(ChatSession.updated_at.desc().nullslast(), ChatSession.id.desc())
        .limit(1)
    )


async def chat_times(user_id: int) -> tuple[datetime | None, datetime | None]:
    """最近私聊会话里他最后一条、我最后一条消息的时间。"""

    from nonebot_plugin_orm import get_session

    async with get_session() as session:
        session_id = await latest_session_id(session, user_id)
        if session_id is None:
            return None, None
        rows = (
            await session.execute(
                select(ChatMessage.role, func.max(ChatMessage.created_at))
                .where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.is_deleted.is_(False),
                )
                .group_by(ChatMessage.role)
            )
        ).all()
    found = {str(role): moment for role, moment in rows}
    return found.get("user"), found.get("assistant")


async def record_outgoing(user_id: int, text: str, now: datetime) -> None:
    """把主动发出的消息记进最近的私聊会话；没有会话就不记。"""

    from nonebot_plugin_orm import get_session

    async with get_session() as session:
        session_id = await latest_session_id(session, user_id)
        if session_id is None:
            return
        session.add(
            ChatMessage(
                session_id=int(session_id),
                role="assistant",
                content=text,
                created_at=now,
            )
        )
        await session.commit()
