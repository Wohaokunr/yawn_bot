"""Bind explicit imports of the speaker's current document to the QQ inbox."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    check_media_download,
)
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)

from . import sandbox_policy
from .sandbox_client import SandboxClient, SandboxError, supports_feature
from .sandbox_inbox import Attachment, _Fetch, effective_max_bytes, write_inbox_file
from .sandbox_refs import SANDBOX_REF_PREFIX
from .tool_args import ERROR_PERMISSION, ToolError
from .tool_execution import NativeToolBinding, ToolHandlerResult

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import Attachment as NativeAttachment

    from .tool_execution import ToolExecutionContext


def group_inbox_binding(  # noqa: C901, PLR0913 - scope and per-turn authorization
    *,
    bot: Bot,
    document: NativeAttachment,
    group_id: int,
    workspace: str,
    allowed: Callable[[], Awaitable[bool]],
    require_context: Callable[[ToolExecutionContext], None],
) -> NativeToolBinding | None:
    name = document.file_name or ""
    declared = document.size_bytes
    if (
        document.kind is not AttachmentKind.DOCUMENT
        or not name.lower().endswith((".txt", ".csv"))
        or not declared
    ):
        return None

    attachment = Attachment("1", "file", "current", {"name": name}, 1)

    async def available() -> bool:
        return await allowed() and sandbox_policy.load_settings().inbox_allows("file")

    def fits(health: dict[str, Any]) -> bool:
        settings = sandbox_policy.load_settings()
        daily = settings.inbox_group_daily_mb * 1024 * 1024
        return declared <= effective_max_bytes(settings, health) and (
            not daily
            or sandbox_policy.inbox_usage(group_id)["bytes"] + declared <= daily
        )

    async def execute(
        args: dict[str, Any], context: ToolExecutionContext
    ) -> ToolHandlerResult:
        require_context(context)
        if args or not await available():
            raise ToolError("只可入箱本人本条消息中的原始附件", code=ERROR_PERMISSION)
        client = SandboxClient()
        try:
            health = await sandbox_policy.require_offline_private_runner(client)
            if not supports_feature(health, "upload_guard") or not fits(health):
                raise ToolError(
                    "入箱不可用或附件超过配额，未下载附件", code=ERROR_PERMISSION
                )
            check_media_download(Platform.TELEGRAM, file_name=name, size_bytes=declared)
            if not await available():
                raise ToolError("附件入箱授权已撤销", code=ERROR_PERMISSION)
            data = await TelegramFileDownload(bot).download(
                document.file_id, file_name=name, size_bytes=declared
            )
            if len(data) != declared or not await available() or not fits(health):
                raise ToolError(
                    "附件大小不符或授权已变化，未写入", code=ERROR_PERMISSION
                )
            _, path, response = await write_inbox_file(
                client,
                workspace,
                attachment,
                _Fetch(data, "telegram"),
                quota_mb=sandbox_policy.load_settings().disk_quota_mb,
                overwrite=False,
                neutralize=True,
            )
        except (
            sandbox_policy.SandboxPolicyError,
            TelegramFileDownloadError,
            MediaSizeLimitError,
        ):
            raise ToolError("附件未能入箱", code=ERROR_PERMISSION) from None
        except SandboxError as exc:
            msg = (
                "收件箱已有同名文件，未覆盖"
                if exc.code == "exists"
                else "未确认附件已入箱"
            )
            raise ToolError(msg, code=ERROR_PERMISSION) from None

        item = response.get("file") if isinstance(response, dict) else None
        if (
            not isinstance(item, dict)
            or item.get("path") != path
            or item.get("size") != declared
        ):
            raise ToolError("未确认附件已入箱", code=ERROR_PERMISSION)
        sandbox_policy.record_inbox_usage(group_id, files=1, size=declared)
        return ToolHandlerResult(
            {"imported": [{"path": f"{SANDBOX_REF_PREFIX}{path}", "size": declared}]}
        )

    return NativeToolBinding(available=available, execute=execute, fields=frozenset())
