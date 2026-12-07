"""Native delivery of current-turn, confirmed private computer artifacts only."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nonebot.adapters.telegram import Bot

from src.plugins.yawn_core.platform.capabilities import MediaKind, platform_capabilities
from src.plugins.yawn_core.platform.identity import Platform
from src.plugins.yawn_core.platform.outbound import (
    MediaSizeLimitError,
    OutboundMediaItem,
    OutboundMediaPlan,
)
from src.plugins.yawn_core.platform.telegram_media import TelegramMediaOutbound
from src.plugins.yawn_core.platform.telegram_rate_limit import (
    TelegramOutboundAuthorizationError,
)

from .private_computer import _read_workspace_for_send, telegram_inbox_scope
from .private_delivery import NativeArtifactReceipt
from .sandbox_refs import SANDBOX_REF_PREFIX, parse_sandbox_ref
from .sticker_meta import image_info
from .tool_args import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from src.plugins.yawn_core.platform.message import IncomingMessage

    from .private_delivery import OutItem
    from .telegram_private_history import TelegramTextHistoryKey

_MAX_ATTESTED_FILES = 12


@dataclass(frozen=True, slots=True, repr=False)
class _Artifact:
    filename: str
    size: int
    kind: str


def _created_artifact(row: object) -> tuple[str, _Artifact] | None:
    if not isinstance(row, dict) or row.get("created") is not True:
        return None
    path, size, kind = row.get("path"), row.get("size"), row.get("kind")
    if not (
        isinstance(path, str)
        and type(size) is int
        and size > 0
        and isinstance(kind, str)
        and not (path == "inbox" or path.startswith("inbox/"))
    ):
        return None
    ref = f"{SANDBOX_REF_PREFIX}{path}"
    try:
        if parse_sandbox_ref(ref) != path:
            return None
    except ValueError:
        return None
    return ref, _Artifact(path.rsplit("/", 1)[-1], size, kind)


def _attested_outputs(
    workspace: str, run: Mapping[str, object] | None
) -> dict[str, _Artifact]:
    if run is None:
        return {}
    files, run_id, network = (run.get(key) for key in ("files", "run_id", "network"))
    if not (
        run.get("workspace") == workspace
        and run.get("status") == "ok"
        and type(run.get("exit_code")) is int
        and run["exit_code"] == 0
        and isinstance(run_id, str)
        and run_id
        and isinstance(network, dict)
        and network.get("allowed") is False
        and network.get("enforced") is True
        and isinstance(files, list)
    ):
        return {}
    return dict(
        proof
        for file in files[:_MAX_ATTESTED_FILES]
        if (proof := _created_artifact(file)) is not None
    )


def _same_private_target(
    bot: Bot, incoming: IncomingMessage, owner: TelegramTextHistoryKey
) -> bool:
    return (
        isinstance(bot, Bot)
        and bot.self_id == str(owner.bot_id)
        and incoming.platform is Platform.TELEGRAM
        and incoming.scope == "private"
        and incoming.sender == incoming.chat == owner.actor.user
        and not incoming.forwarded
    )


def _matches_file(data: bytes, kind: str, proof: _Artifact, *, as_photo: bool) -> bool:
    if len(data) != proof.size or kind != proof.kind:
        return False
    if not as_photo:
        return True
    info = image_info(data)
    return info.known and not info.animated and info.kind in {"png", "jpeg"}


def _oversize_notice(error: MediaSizeLimitError, kind: MediaKind) -> str:
    document_limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
        MediaKind.DOCUMENT
    )
    if (
        kind is MediaKind.PHOTO
        and document_limit is not None
        and error.size_bytes <= document_limit
    ):
        recovery = "你可以说：把刚才的图片复制成新产物，作为文件原样发给我。"
    else:
        recovery = (
            "你可以说：把刚才的文件按每份 20 MiB 分卷，按顺序发给我。"
            "下载后按 .part001、.part002 的顺序拼回。"
        )
    return f"{error} 原文件还在你的虚拟电脑里。{recovery} 不会自动压缩或重发。"


async def _send_native_artifact(
    bot: Bot,
    plan: OutboundMediaPlan,
    data: bytes,
    before_attempt: Callable[[], Awaitable[bool]],
) -> NativeArtifactReceipt:
    try:
        (message_id,) = await TelegramMediaOutbound(bot).send_media(
            plan, (data,), before_attempt=before_attempt
        )
    except TelegramOutboundAuthorizationError:
        return NativeArtifactReceipt("authorization_lost")
    except Exception:  # noqa: BLE001 - a possibly delivered upload must not be replayed
        return NativeArtifactReceipt("unknown")
    return NativeArtifactReceipt("confirmed", message_id=message_id)


def telegram_private_artifact_sender(
    bot: Bot,
    incoming: IncomingMessage,
    owner: TelegramTextHistoryKey,
    verified_run: Mapping[str, object] | None,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> Callable[[OutItem], Awaitable[NativeArtifactReceipt]]:
    """Bind one final reply to the latest raw, trusted runner receipt of that turn.

    The caller must serialize same-workspace activity through final delivery,
    discard receipts on another attempt and never use tool JSON from the model
    as evidence. This is not a history, permission grant, or artifact fetch tool.
    """
    same_target = _same_private_target(bot, incoming, owner)
    workspace = telegram_inbox_scope(owner)
    outputs = _attested_outputs(workspace, verified_run) if same_target else {}

    async def send(item: OutItem) -> NativeArtifactReceipt:
        if not same_target or await before_attempt() is not True:
            return NativeArtifactReceipt("authorization_lost")
        proof = outputs.pop(item.value, None)
        if (
            proof is None
            or item.kind not in {"image", "file"}
            or (item.kind == "image" and proof.kind != "image")
        ):
            return NativeArtifactReceipt("not_sent")
        kind = MediaKind.PHOTO if item.kind == "image" else MediaKind.DOCUMENT
        try:
            plan = OutboundMediaPlan(
                owner.actor.user,
                (OutboundMediaItem(kind, proof.filename, proof.size),),
            )
            data, actual_kind, _ = await _read_workspace_for_send(
                workspace, item.value, max_bytes=proof.size
            )
        except MediaSizeLimitError as error:
            return NativeArtifactReceipt(
                "not_sent", notice=_oversize_notice(error, kind)
            )
        except ToolError:
            return NativeArtifactReceipt("not_sent")
        if not _matches_file(
            data, actual_kind, proof, as_photo=kind is MediaKind.PHOTO
        ):
            return NativeArtifactReceipt("not_sent")
        return await _send_native_artifact(bot, plan, data, before_attempt)

    return send
