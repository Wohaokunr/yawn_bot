# ruff: noqa: TRY003 - localized errors are returned through the shared moderation UI.
"""Telegram has no notice board: track only this Bot's confirmed announcement posts.

Use QQ's existing per-group file, bounds, content policy, duplicate matching and
audit. Never enumerate arbitrary pins or accept a model-supplied message ID.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from nonebot.adapters.telegram.exception import TelegramAdapterException

from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
from src.plugins.yawn_core.yawn_agent.group import group_manage
from src.plugins.yawn_core.yawn_agent.tools.handlers.notice import duplicate_notice

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.yawn_agent.tools.execution import (
        ToolExecutionContext,
        ToolHandlerResult,
    )
    from src.yawn_telegram_adapter import Adapter


# Serialize only competing writes in the same Bot + room in this worker.
_locks: WeakValueDictionary[tuple[str, int], asyncio.Lock] = WeakValueDictionary()
_DELETE_WINDOW = 48 * 60 * 60
_LIST_SCOPE = (
    "本 Bot 在本群经确认发布、仍有回执的最近公告记录，不包含其他置顶或群历史。"
)

TOOL_FOR_ACTION = {
    "announce": "create_group_announcement",
    "delete_notice": "delete_group_notice",
}


@dataclass(slots=True)
class TelegramNotices:
    bot: Bot
    adapter: Adapter
    chat: int
    group_key: int
    after: int
    allowed: Callable[[], Awaitable[bool]]
    # Only a verified private relay may set this canonical, never model-supplied ID.
    # Legacy/group receipts with no issuer are deliberately invisible in private.
    private_issuer: int | None = None

    def _rows(self) -> list[dict[str, Any]]:
        return [
            row
            for row in reversed(
                group_manage.load(self.group_key, strict=True)["telegram_notices"]
            )
            if row.get("bot") == self.bot.self_id and row.get("chat") == self.chat
        ]

    def _mine(self, row: dict[str, Any]) -> bool:
        return self.private_issuer is None or row.get("issuer") == self.private_issuer

    def listed(self) -> list[dict[str, Any]]:
        return [
            {k: row[k] for k in ("notice_id", "content", "publish_time")}
            for row in self._rows() if self._mine(row)
        ]

    async def require_allowed(self) -> None:
        if not await self.allowed():
            raise group_manage.ManageError("本群授权或管理权限已变化，没有执行操作。")

    def _lock(self) -> asyncio.Lock:
        return _locks.setdefault((self.bot.self_id, self.chat), asyncio.Lock())

    async def publish(self, content: str, *, pinned: bool) -> dict[str, Any]:
        async with self._lock():
            await self.require_allowed()
            # Duplicate suppression is group-wide, including other administrators.
            if duplicate_notice(self._rows(), content):
                raise group_manage.ManageError("本群已有相同公告，未重复发布。")
            receipt = await self.adapter.send_guarded_group_agent_text(
                self.bot,
                chat_id=self.chat,
                text=content,
                before_attempt=self.allowed,
                verify_sent_text=True,
            )
            if not receipt or receipt <= self.after:
                raise group_manage.ManageError(
                    "未收到此 Bot 在本群发布该正文的有效回执。"
                )
            notice_id = f"tg:{self.bot.self_id}:{self.chat}:{receipt}"
            row = {
                "notice_id": notice_id,
                "receipt": receipt,
                "bot": self.bot.self_id,
                "chat": self.chat,
                "content": content,
                "created": time.time(),
                "publish_time": now_beijing().strftime("%Y-%m-%d %H:%M:%S"),
            }

            if self.private_issuer is not None:
                row["issuer"] = self.private_issuer

            def record(data: dict[str, Any]) -> None:
                data["telegram_notices"] = [*data["telegram_notices"], row][
                    -group_manage.SENT_LIMIT :
                ]

            try:
                group_manage.update(self.group_key, record)
            except OSError:
                # Telegram already accepted the post. Do not claim it failed or resend.
                return {"notice_id": notice_id, "indexed": False, "pinned": False}
            pin_ok = False
            if pinned:
                try:
                    await self.require_allowed()
                    pin_ok = (
                        await self.bot.pin_chat_message(
                            chat_id=self.chat,
                            message_id=receipt,
                            disable_notification=True,
                        )
                        is True
                    )
                except (
                    group_manage.ManageError,
                    TelegramAdapterException,
                    ValueError,
                    TimeoutError,
                ):
                    pass  # Report the partial success, keep the delivered receipt.
            return {"notice_id": notice_id, "indexed": True, "pinned": pin_ok}

    async def delete(self, notice_id: str) -> bool:
        async with self._lock():
            await self.require_allowed()
            row = next(
                (row for row in self._rows() if row["notice_id"] == notice_id), None
            )
            if (
                row is None
                or not self._mine(row)
                or notice_id != f"tg:{self.bot.self_id}:{self.chat}:{row['receipt']}"
            ):
                raise group_manage.ManageError(
                    "本群没有这条由当前 Bot 确认发布的公告。"
                )
            if time.time() - row["created"] >= _DELETE_WINDOW:
                raise group_manage.ManageError(
                    "Telegram 不允许 Bot 撤回发布满 48 小时的公告，请在群里手动处理。"
                )
            if (
                await self.bot.delete_message(
                    chat_id=self.chat, message_id=row["receipt"]
                )
                is not True
            ):
                raise group_manage.ManageError("Telegram 未确认该公告已删除。")

            def remove(data: dict[str, Any]) -> None:
                data["telegram_notices"] = [
                    r
                    for r in data["telegram_notices"]
                    if r.get("notice_id") != notice_id
                ]

            try:
                group_manage.update(self.group_key, remove)
            except OSError:
                return False  # Deletion succeeded; only the local index is stale.
            return True

    async def read_tool(
        self, args: dict[str, Any], _ctx: ToolExecutionContext
    ) -> ToolHandlerResult:
        from src.plugins.yawn_core.yawn_agent.tools.execution import ToolHandlerResult
        from src.plugins.yawn_core.yawn_agent.tools.handlers.notice import (
            filter_notices,
        )

        await self.require_allowed()
        return ToolHandlerResult(
            {"scope": _LIST_SCOPE, "notices": filter_notices(self.listed(), args)}
        )
