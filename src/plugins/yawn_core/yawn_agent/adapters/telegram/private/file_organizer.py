"""Owner-confirmed copies or a single move using the original workspace ports."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic
from typing import TYPE_CHECKING, Literal

from src.plugins.yawn_core.yawn_agent.private.computer import telegram_inbox_scope
from src.plugins.yawn_core.yawn_agent.sandbox.client import (
    SandboxClient,
    SandboxError,
    supports_feature,
)
from src.plugins.yawn_core.yawn_agent.sandbox.computer_kits import schema_for
from src.plugins.yawn_core.yawn_agent.sandbox.policy import (
    SandboxPolicyError,
    load_settings,
    require_offline_private_runner,
    reserve_run,
    reserve_scoped_private_run,
)
from src.plugins.yawn_core.yawn_agent.sandbox.refs import (
    SANDBOX_REF_PREFIX,
    parse_sandbox_ref,
)
from src.plugins.yawn_core.yawn_agent.tools.args import (
    ToolError,
    validate_tool_arguments,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .history import TelegramTextHistoryKey

_MAX_BYTES = 4 * 1024 * 1024
_TTL = 120
_TOKEN_LENGTH = 16
_MAX_NAME_BYTES = 200
_MAX_COPIES = 4
_MAX_COMPONENTS = 9
_ACTIONS = {"复制", "移动", "改名", "新建目录"}
CONFIRM = "确认整理"
OPERATIONS = _ACTIONS | {CONFIRM}
_UNKNOWN = "未能确认文件整理结果。请查目录，不会自动重试。"


@dataclass(frozen=True, slots=True, repr=False)
class _Transfer:
    operation: Literal["copy", "move", "mkdir"]
    label: str
    source: str
    target: str


@dataclass(frozen=True, slots=True, repr=False)
class _Selected:
    transfer: _Transfer
    size: int
    digest: str


@dataclass(frozen=True, slots=True, repr=False)
class _Proposal:
    files: tuple[_Selected, ...]
    token: str
    expires: float


_pending: dict[TelegramTextHistoryKey, _Proposal] = {}


def _direct(ref: str, dirs: set[str]) -> str | None:
    if not ref.startswith(SANDBOX_REF_PREFIX) or not ref.isprintable():
        return None
    try:
        path = parse_sandbox_ref(ref)
    except ValueError:
        return None
    parts = path.split("/")
    if (
        ref != SANDBOX_REF_PREFIX + path or parts[0] not in dirs
        or not 1 < len(parts) <= _MAX_COMPONENTS
        or len(path.encode("utf-8")) > _MAX_NAME_BYTES
        or any(
            not item or item.startswith(".") or item != item.strip()
            or ":" in item or "\\" in item for item in parts[1:]
        )
    ):
        return None
    return path


def _transfer(action: str, raw: str) -> _Transfer | None:  # noqa: PLR0911
    if action == "新建目录":
        folder = _direct(raw.removesuffix("/"), {"out"})
        return _Transfer("mkdir", action, "", folder) if folder else None
    fields = raw.split(" -> ")
    if action not in _ACTIONS or len(fields) != 2:  # noqa: PLR2004
        return None
    source, target = _direct(fields[0], {"inbox", "out"}), _direct(fields[1], {"out"})
    if source is None or target is None or source == target:
        return None
    if action == "改名" and (
        not source.startswith("out/")
        or source.rpartition("/")[0] != target.rpartition("/")[0]
    ):
        return None
    operation: Literal["copy", "move"] = "copy" if action == "复制" else "move"
    schema = schema_for(f"files.{operation}")
    if schema is None:
        return None
    try:
        validate_tool_arguments(
            f"files.{operation}", *schema, {"path": source, "output": target}
        )
    except ToolError:
        return None
    return _Transfer(operation, action, source, target)


def _transfers(action: str, raw: str) -> tuple[_Transfer, ...]:
    """No patterns, recursive operations, chained copies, batch moves or overwrites."""
    lines = raw.split("\n")
    if len(lines) > (_MAX_COPIES if action == "复制" else 1):
        return ()
    pairs: list[_Transfer] = []
    paths: set[str] = set()
    for line in lines:
        op = _transfer(action, line)
        if not op or op.source in paths or op.target in paths:
            return ()
        paths.update((op.source, op.target))
        pairs.append(op)
    return tuple(pairs)


def valid_organizer_request(action: str, arg: str) -> bool:
    return (
        len(arg) == _TOKEN_LENGTH
        if action == CONFIRM
        else bool(_transfers(action, arg))
    )


async def _preview(
    client: SandboxClient,
    workspace: str,
    transfers: tuple[_Transfer, ...],
    current: Callable[[], Awaitable[bool]],
    *,
    group: tuple[int, int] | None = None,
) -> _Proposal | None:
    settings = load_settings()
    if not settings.enabled or not (
        settings.group_open(group[0]) if group else settings.private_enabled
    ):
        raise SandboxPolicyError("sandbox_closed", "管理员没有开放此工作区。")
    health = await require_offline_private_runner(client)
    if not supports_feature(health, "confirmed_file_transfer"):
        raise SandboxPolicyError(
            "sandbox_unsafe", "当前虚拟电脑不支持安全整理，未修改文件。"
        )
    limit = settings.inbox_max_file_mb if group else settings.private_file_mb
    remaining = min(_MAX_BYTES, limit * 1024 * 1024)
    files = []
    for op in transfers:
        if not await current():
            return None
        if op.operation == "mkdir":
            files.append(_Selected(op, 0, ""))
            continue
        if remaining <= 0:
            raise SandboxError("too_large", "文件超过整理上限。")
        data, _, _ = await client.read_file(workspace, op.source, max_bytes=remaining)
        remaining -= len(data)
        if remaining < 0:
            raise SandboxError("too_large", "文件超过整理上限。")
        files.append(_Selected(op, len(data), sha256(data).hexdigest()))
    return _Proposal(tuple(files), token_urlsafe(12), monotonic() + _TTL)


async def _apply_one(  # noqa: PLR0913, PLR0911 - one confirmed receipt or refusal
    client: SandboxClient,
    workspace: str,
    file: _Selected,
    expires: float,
    current: Callable[[], Awaitable[bool]],
    *,
    group: tuple[int, int] | None,
) -> tuple[bool, str]:
    op = file.transfer
    if group:
        await require_offline_private_runner(client)
        reservation = await reserve_run(*group, actor_is_admin=True)
    else:
        reservation = await reserve_scoped_private_run(workspace, client=client)
    settings = reservation.settings
    file_limit = settings.inbox_max_file_mb if group else settings.private_file_mb
    quota = settings.disk_quota_mb if group else settings.private_disk_quota_mb
    submitted = False
    try:
        if (
            expires <= monotonic()
            or not await current()
            or file.size > file_limit * 1024 * 1024
        ):
            return False, "整理授权已失效，未修改文件。"
        submitted = True
        if op.operation == "mkdir":
            result = await client.make_dir(workspace, op.target)
            if not isinstance(result, dict) or result.get("path") != op.target:
                return False, _UNKNOWN
            return True, f"目录已就绪 sandbox:{op.target}/。"
        result = await client.transfer_regular_file(
            workspace,
            operation=op.operation,
            source=op.source,
            target=op.target,
            sha256=file.digest,
            quota_mb=quota,
        )
    except SandboxError as exc:
        if exc.status is not None and exc.code in {
            "source_changed",
            "exists",
            "not_found",
            "too_large",
            "quota_exceeded",
            "invalid_path",
            "invalid_args",
            "busy",
        }:
            submitted = False
            return False, {
                "source_changed": "原文件已变更，请重新预览。",
                "exists": "目标已存在，未覆盖。",
                "quota_exceeded": "空间或文件数量已达上限，未修改文件。",
                "busy": "工作区正忙，请稍后重新预览。",
            }.get(exc.code, "没有完成整理；请检查文件和目标位置。")
        return False, _UNKNOWN
    finally:
        if not submitted:
            reservation.refund()
    row = result.get("file") if isinstance(result, dict) else None
    if not (
        isinstance(row, dict)
        and row.get("path") == op.target
        and type(row.get("size")) is int
        and row["size"] == file.size
        and result.get("sha256") == file.digest
        and result.get("workspace") == workspace
        and result.get("source") == op.source
        and result.get("operation") == op.operation
    ):
        return False, _UNKNOWN
    return True, f"已{op.label}到 sandbox:{op.target}。"


async def _apply(
    client: SandboxClient,
    workspace: str,
    proposal: _Proposal,
    current: Callable[[], Awaitable[bool]],
    *,
    group: tuple[int, int] | None = None,
) -> str:
    notices = []
    for file in proposal.files:
        try:
            ok, result = await _apply_one(
                client, workspace, file, proposal.expires, current, group=group
            )
        except SandboxPolicyError as exc:
            ok, result = False, str(exc)
        if not ok:
            if len(proposal.files) == 1:
                return result
            notices.append(f"第 {len(notices) + 1} 项：{result} 后续项未执行。")
            break
        notices.append(result)
    return "\n".join(notices)


def _preview_text(proposal: _Proposal, *, in_group: bool = False) -> str:
    rows = [
        f"将创建目录 sandbox:{item.transfer.target}/。"
        if item.transfer.operation == "mkdir" else
        f"将{item.transfer.label}：sandbox:{item.transfer.source}（{item.size} 字节）\n"
        f"目标：sandbox:{item.transfer.target}。"
        for item in proposal.files
    ]
    policy = "不会覆盖同名文件。"
    if len(rows) > 1:
        policy += "逐项计入配额并复制，失败即停，已复制的文件保留。"
    how = (
        "只整理本人在本群的工作区，不发文件内容。请本人回复原预览发送 /群电脑 确认。"
        if in_group else f"两分钟内发送：/虚拟电脑 {CONFIRM} {proposal.token}"
    )
    return "\n".join([*rows, policy, how])


async def workspace_transfer(
    action: str,
    arg: str,
    scope: TelegramTextHistoryKey,
    *,
    current: Callable[[], Awaitable[bool]],
    reply: Callable[[str], Awaitable[tuple[str, ...] | None]],
) -> tuple[str, ...] | None:
    for key in [k for k, row in _pending.items() if row.expires <= monotonic()]:
        _pending.pop(key, None)
    if not await current():
        _pending.pop(scope, None)
        return None
    client = SandboxClient()
    workspace = telegram_inbox_scope(scope)
    try:
        if action == CONFIRM:
            pending = _pending.get(scope)
            if pending is None or pending.token != arg:
                return await reply("整理确认无效或已过期，请重新指定文件。")
            del _pending[scope]
            notice = await _apply(client, workspace, pending, current)
        else:
            transfers = _transfers(action, arg)
            if not transfers:
                return None
            _pending.pop(scope, None)
            proposal = await _preview(client, workspace, transfers, current)
            if proposal is None or not await current():
                return None
            notice = _preview_text(proposal)
            sent = await reply(notice)
            if sent and sent[0].isdigit() and int(sent[0]) > 0 and await current():
                _pending[scope] = proposal
            return sent
    except SandboxPolicyError as exc:
        notice = str(exc)
    except SandboxError:
        notice = "无法读取指定的普通文件，未修改。总量不超过 4 MiB，并遵守私聊配额。"
    return await reply(notice) if await current() else None
