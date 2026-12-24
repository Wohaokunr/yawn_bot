"""Native delivery of current-turn, confirmed private computer artifacts only."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, TypedDict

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
from src.plugins.yawn_core.yawn_agent.private.computer import (
    _read_workspace_for_send,
    computer_status,
    telegram_inbox_scope,
)
from src.plugins.yawn_core.yawn_agent.private.delivery import NativeArtifactReceipt
from src.plugins.yawn_core.yawn_agent.sandbox.refs import (
    SANDBOX_REF_PREFIX,
    parse_sandbox_ref,
)
from src.plugins.yawn_core.yawn_agent.stickers.meta import image_info
from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from src.plugins.yawn_core.platform.message import IncomingMessage
    from src.plugins.yawn_core.yawn_agent.private.delivery import OutItem

    from .history import TelegramTextHistoryKey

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


_BACKGROUND_ARTIFACT = re.compile(
    r"sandbox:out/background-[0-9a-f]{16}\.(?:png|xlsx|csv|pdf)"
)


class BackgroundArtifact(TypedDict):
    ref: str
    size: int
    kind: str
    digest: str


def parse_background_artifact(value: object) -> BackgroundArtifact | None:
    if not isinstance(value, dict):
        return None
    ref, size = value.get("ref"), value.get("size")
    kind, digest = value.get("kind"), value.get("digest")
    limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
        MediaKind.DOCUMENT
    )
    if not (
        isinstance(ref, str) and _BACKGROUND_ARTIFACT.fullmatch(ref)
        and type(size) is int and 0 < size <= (limit or 0)
        and isinstance(kind, str) and kind
        and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
    ):
        return None
    return {"ref": ref, "size": size, "kind": kind, "digest": digest}


async def capture_background_artifact(
    owner: TelegramTextHistoryKey,
    ref: str,
    run: Mapping[str, object] | None,
    *,
    current: Callable[[], Awaitable[bool]],
) -> BackgroundArtifact | None:
    """Bind a task to one generated file, not future content at the same path."""
    workspace = telegram_inbox_scope(owner)
    proof = _attested_outputs(workspace, run).get(ref)
    limit = platform_capabilities(Platform.TELEGRAM).max_upload_bytes(
        MediaKind.DOCUMENT
    )
    if (
        proof is None or not _BACKGROUND_ARTIFACT.fullmatch(ref)
        or proof.size > (limit or 0) or not await current()
    ):
        return None
    try:
        data, kind, _ = await _read_workspace_for_send(
            workspace, ref, max_bytes=proof.size
        )
    except ToolError:
        return None
    if not _matches_file(data, kind, proof, as_photo=False) or not await current():
        return None
    return {
        "ref": ref, "size": proof.size, "kind": proof.kind,
        "digest": sha256(data).hexdigest(),
    }


async def verify_background_artifact(
    owner: TelegramTextHistoryKey, artifact: BackgroundArtifact,
    *, current: Callable[[], Awaitable[bool]],
) -> bool:
    if not await current():
        return False
    try:
        data, kind, _ = await _read_workspace_for_send(
            telegram_inbox_scope(owner), artifact["ref"], max_bytes=artifact["size"],
        )
    except ToolError:
        return False
    return _same_content(artifact, data, kind) and await current()


def _same_content(artifact: BackgroundArtifact, data: bytes, kind: str) -> bool:
    return (
        len(data) == artifact["size"] and kind == artifact["kind"]
        and sha256(data).hexdigest() == artifact["digest"]
    )


async def send_background_artifact(
    bot: Bot,
    incoming: IncomingMessage,
    owner: TelegramTextHistoryKey,
    artifact: BackgroundArtifact,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> NativeArtifactReceipt:
    """Use the normal native upload and receipt without accepting a model marker."""
    if not _same_private_target(bot, incoming, owner):
        return NativeArtifactReceipt("authorization_lost")
    return await send_scoped_background_artifact(
        bot, owner, artifact, before_attempt=before_attempt,
    )


async def send_scoped_background_artifact(
    bot: Bot,
    owner: TelegramTextHistoryKey,
    artifact: BackgroundArtifact,
    *,
    before_attempt: Callable[[], Awaitable[bool]],
) -> NativeArtifactReceipt:
    """For an authorized original request or current scheduled DM firing."""
    if bot.self_id != str(owner.bot_id) or not await before_attempt():
        return NativeArtifactReceipt("authorization_lost")
    try:
        data, kind, filename = await _read_workspace_for_send(
            telegram_inbox_scope(owner), artifact["ref"], max_bytes=artifact["size"],
        )
        if not _same_content(artifact, data, kind):
            return NativeArtifactReceipt("not_sent")
        plan = OutboundMediaPlan(
            owner.actor.user,
            (OutboundMediaItem(MediaKind.DOCUMENT, filename, len(data)),),
        )
    except (ToolError, MediaSizeLimitError):
        return NativeArtifactReceipt("not_sent")
    return await _send_native_artifact(bot, plan, data, before_attempt)


async def send_requested_workspace_file(  # noqa: PLR0911 - guarded exact retrieval
    bot: Bot, incoming: IncomingMessage, owner: TelegramTextHistoryKey, ref: str,
    *, before_attempt: Callable[[], Awaitable[bool]],
) -> NativeArtifactReceipt:
    """Return one explicitly named existing file to its owner, type-independent."""
    if not _same_private_target(bot, incoming, owner) or not await before_attempt():
        return NativeArtifactReceipt("authorization_lost")
    ready, _reason = await computer_status()
    if not ready:
        return NativeArtifactReceipt("not_sent", notice="你的虚拟电脑暂不可用。")
    if not await before_attempt():
        return NativeArtifactReceipt("authorization_lost")
    limits = platform_capabilities(Platform.TELEGRAM)
    limit = limits.max_upload_bytes(MediaKind.DOCUMENT)
    if limit is None:
        return NativeArtifactReceipt("not_sent")
    try:
        data, _kind, filename = await _read_workspace_for_send(
            telegram_inbox_scope(owner), ref, max_bytes=limit,
        )
        plan = OutboundMediaPlan(
            owner.actor.user,
            (OutboundMediaItem(MediaKind.DOCUMENT, filename, len(data)),),
        )
    except MediaSizeLimitError as exc:
        return NativeArtifactReceipt(
            "not_sent", notice=_oversize_notice(exc, MediaKind.DOCUMENT),
        )
    except ToolError as exc:
        return NativeArtifactReceipt("not_sent", notice=str(exc))
    if not data:
        return NativeArtifactReceipt("not_sent", notice="文件为空，未发送。")
    return await _send_native_artifact(bot, plan, data, before_attempt)
