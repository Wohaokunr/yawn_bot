# ruff: noqa: TID252
"""Bind explicit imports of the speaker's own document to the QQ inbox."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from nonebot.adapters.telegram.event import GroupMessageEvent

from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.message import AttachmentKind
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    check_media_download,
)
from src.plugins.yawn_core.platform.telegram import (
    incoming_with_attachments_from_telegram,
)
from src.plugins.yawn_core.platform.telegram_file import (
    TelegramFileDownload,
    TelegramFileDownloadError,
)
from src.plugins.yawn_core.yawn_agent.sandbox import policy as sandbox_policy
from src.plugins.yawn_core.yawn_agent.sandbox.client import (
    SandboxClient,
    SandboxError,
    supports_feature,
)
from src.plugins.yawn_core.yawn_agent.sandbox.inbox import (
    Attachment,
    _Fetch,
    effective_max_bytes,
    write_inbox_file,
)
from src.plugins.yawn_core.yawn_agent.sandbox.refs import SANDBOX_REF_PREFIX
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_PERMISSION, ToolError
from src.plugins.yawn_core.yawn_agent.tools.execution import (
    NativeToolBinding,
    ToolHandlerResult,
)
from src.yawn_telegram_media_update import GROUP_FILE_IMPORT_REQUEST

from ..private.attachment_export import _original

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nonebot.adapters.telegram import Bot

    from src.plugins.yawn_core.platform.message import Attachment as NativeAttachment
    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.tools.execution import ToolExecutionContext


_REPLY_HANDLE = "quoted-own-document"


def quoted_group_document(
    event: GroupMessageEvent,
    incoming: IncomingMessage,
    request: str,
) -> NativeAttachment | None:
    """A native quote of one original document from this speaker in this room."""
    if (
        not GROUP_FILE_IMPORT_REQUEST.fullmatch(request)
        or not isinstance(event, GroupMessageEvent)
        or not _original(event)
        or incoming.forwarded
        or getattr(event, "edit_date", None) is not None
        or incoming.message_id != str(event.message_id)
        or not incoming.text.rstrip().endswith(request)
        or not isinstance(quoted := event.reply_to_message, GroupMessageEvent)
        or not 0 < quoted.message_id < event.message_id
        or quoted.media_group_id is not None
        or not _original(quoted)
        or (source := incoming_with_attachments_from_telegram(quoted)) is None
        or source.forwarded
        or (source.sender, source.chat) != (incoming.sender, incoming.chat)
        or len(source.attachments) != 1
    ):
        return None
    (document,) = source.attachments
    return document if document.kind is AttachmentKind.DOCUMENT else None


def group_inbox_binding(  # noqa: C901, PLR0913 - scope and per-turn authorization
    *,
    bot: Bot,
    document: NativeAttachment,
    group_id: int,
    workspace: str,
    allowed: Callable[[], Awaitable[bool]],
    require_context: Callable[[ToolExecutionContext], None],
    quoted: bool = False,
) -> NativeToolBinding | None:
    name = document.file_name or "document.bin"
    declared = document.size_bytes
    # A native document is just bytes here. Previewing, extracting and executing
    # are separate QQ tools with their own type checks and authorization.
    if (
        document.kind is not AttachmentKind.DOCUMENT
        or declared is None
        or declared <= 0
    ):
        return None

    attachment = Attachment(
        "1",
        "file",
        "reply" if quoted else "current",
        {"name": name},
        1,
    )
    expected = {"file_id": _REPLY_HANDLE} if quoted else {}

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
        if args != expected or not await available():
            raise ToolError("只可入箱本人本轮明确指定的原始附件", code=ERROR_PERMISSION)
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

    if quoted:
        return NativeToolBinding(
            available=available,
            execute=execute,
            fields=frozenset({"file_id"}),
            options={"file_id": (_REPLY_HANDLE,)},
            property_overrides={
                "file_id": {
                    "type": "string",
                    "description": "仅限本轮本人原始引用的文档",
                },
            },
        )
    return NativeToolBinding(available=available, execute=execute, fields=frozenset())
