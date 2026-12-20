# ruff: noqa: TID252, TRY003, E501, C901
"""代码沙箱工具族：在本群的沙箱工作区里运行 Python / 终端命令、查看与管理产物。

执行发生在独立的隔离容器里（见 ``sandbox/`` 与 ``sandbox_client.py``）；
这里只负责：策略与配额（``sandbox_policy``）、调用 runner、把结果投影成
模型需要的最小信息。产物通过 ``sandbox:<路径>`` 引用交给 ``send_message`` /
``send_file`` 发送，本族工具自己不往群里发任何东西。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from ..log import dbg
from ..sandbox_client import (
    RUN_NOT_STARTED,
    SandboxClient,
    SandboxError,
    cached_health,
    supports_language,
    workspace_for_group,
)
from ..sandbox_output import (
    file_row,
    project_run_result,
    read_workspace_file,
    rejected_run,
    sandbox_tool_error,
)
from ..sandbox_policy import (
    SandboxPolicyError,
    load_settings,
    network_status,
    quota_status,
    reserve_run,
)
from ..sandbox_refs import SANDBOX_REF_PREFIX, tool_file_path
from ..tool_args import (
    ERROR_INVALID_ARGS,
    ERROR_PERMISSION,
    ERROR_UNSUPPORTED,
    ToolError,
)
from ..tool_execution import ToolExecutionContext, ToolHandlerResult
from ..tool_support import _tool_result_limit, readable_size

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ..sandbox_policy import RunReservation

NAMES = frozenset(
    [
        "run_python",
        "run_shell",
        "list_sandbox_files",
        "read_sandbox_file",
        "delete_sandbox_file",
        "sandbox_info",
    ]
)
# runner 忙时等一下再试一次；离线时刷新健康检查后再试一次（常见于 runner 刚重启）。
_BUSY_RETRY_SECONDS = 3.0
_OFFLINE_RETRY_SECONDS = 1.0
_LANGUAGE_LABEL = {"python": "run_python", "shell": "run_shell"}


def _next_step(files: list[dict[str, Any]]) -> str | None:
    kinds = {str(item.get("kind")) for item in files}
    hints = []
    if "image" in kinds:
        hints.append("图片用 send_message 的 image 段发送，file 填上面的 sandbox: 引用")
    if "audio" in kinds:
        hints.append("音频用 send_message 的 record 段发送")
    if kinds & {"table", "text", "document", "archive", "midi", "other", "vector"}:
        hints.append("其他文件可用 send_file 上传群文件（需要管理员开放），或把关键内容直接说出来")
    return "；".join(hints) or None


@dataclass(frozen=True, slots=True)
class ScopedGroupPython:
    """A native room authority, associated with one isolated runner workspace."""

    client: SandboxClient
    workspace: str
    current: Callable[[], Awaitable[bool]]

    async def require_current(self) -> None:
        if not await self.current():
            raise ToolError("当前群代码执行授权已变化", code=ERROR_PERMISSION)


async def run_scoped_group_python(
    code: str, context: ToolExecutionContext, scope: ScopedGroupPython,
) -> ToolHandlerResult:
    await scope.require_current()
    payload = await _execute(code, language="python", args={}, context=context, scope=scope)
    return ToolHandlerResult(payload)


async def _execute(
    code: str,
    *,
    language: str,
    args: dict[str, Any],
    context: ToolExecutionContext,
    scope: ScopedGroupPython | None = None,
) -> dict[str, Any]:
    if not code.strip():
        raise ToolError(
            "code 不能为空" if language == "python" else "command 不能为空",
            code=ERROR_INVALID_ARGS,
        )
    if language != "python":
        health, _error = await cached_health()
        if health is not None and not supports_language(health, language):
            raise ToolError(
                "当前代码沙箱版本还不支持终端命令",
                code=ERROR_UNSUPPORTED,
                hint="改用 run_python：用 pathlib/open 读写文件，用 subprocess.run 调用命令",
            )
    purpose = str(args.get("purpose") or "").strip()[:80]
    ledger = context.ledger
    # 本轮附件还没进电脑（路由没预装沙箱、模型中途才发现）时先放进去，
    # 这样“帮我处理这张图”不会因为文件不在工作区而白跑一次。
    from .inbox import auto_import_for_run

    attachments_note = await auto_import_for_run(context) if scope is None else None
    try:
        reservation = await reserve_run(
            context.group_id,
            context.actor_user_id,
            actor_is_admin=scope is not None or await context.actor_is_admin(),
            # 同一回合里“报错 → 修正 → 再跑”是一件事，不该被冷却打断；
            # 每次运行仍照常计入每日配额。
            skip_cooldown=bool(ledger is not None and ledger.sandbox_runs > 0),
        )
    except SandboxPolicyError as exc:
        raise sandbox_tool_error(exc) from exc
    settings = reservation.settings
    timeout = args.get("timeout_seconds")
    limits = settings.limits(timeout_seconds=int(timeout) if timeout is not None else None)
    meta = {
        "source": "agent",
        "group_id": context.group_id,
        "user_id": context.actor_user_id,
        "purpose": purpose,
    }
    client = scope.client if scope else SandboxClient()
    submit = partial(
        client.run, scope.workspace if scope else workspace_for_group(context.group_id),
        code, language=language, limits=limits, meta=meta, network=False if scope else settings.group_network,
    )
    result = await _run_reserved(submit, reservation, scope)
    if ledger is not None:
        ledger.sandbox_runs += 1
    if scope is not None:
        await scope.require_current()
    dbg(
        f"群 {context.group_id} {_LANGUAGE_LABEL.get(language, language)}: status={result['status']} "
        f"run={result.get('run_id')} {result.get('duration_ms')}ms"
    )
    payload = project_run_result(
        result,
        max_chars=settings.max_output_chars,
        code=code,
        time_limit=limits.get("timeout_seconds"),
    )
    if scope is None and (next_step := _next_step(payload.get("files") or [])):
        payload["next"] = next_step
    if attachments_note:
        payload["attachments"] = attachments_note
    if reservation.waited_seconds:
        payload["waited_for_cooldown"] = f"{reservation.waited_seconds:.1f}s"
    quota = quota_status(context.group_id, context.actor_user_id)
    if "member_left" in quota:
        payload["runs_left_today"] = quota["member_left"]
    return payload


async def _run_reserved(
    submit: Callable[[], Awaitable[dict[str, Any]]],
    reservation: RunReservation,
    scope: ScopedGroupPython | None,
) -> dict[str, Any]:
    # 原生群授权仅覆盖本次提交。QQ 群只在明确未执行时重试一次。
    retry = scope is None
    submitted = False
    try:
        if scope:
            await scope.require_current()
        while True:
            submitted = True
            try:
                result = await submit()
            except SandboxError as exc:
                submitted = exc.code == "uncertain_run"
                if not retry or exc.code != "offline":
                    raise sandbox_tool_error(exc) from exc
                await cached_health(refresh=True)
                await asyncio.sleep(_OFFLINE_RETRY_SECONDS)
            else:
                status = result["status"]
                submitted = status not in RUN_NOT_STARTED
                if submitted:
                    return result
                if not retry or status != "busy":
                    raise rejected_run(result)
                await asyncio.sleep(_BUSY_RETRY_SECONDS)
            retry = False
    finally:
        if not submitted:
            reservation.refund()


async def list_workspace_files(
    args: dict[str, Any], client: SandboxClient, workspace: str
) -> dict[str, Any]:
    limit = _tool_result_limit(args, default=20, maximum=50)
    prefix = str(args.get("prefix") or "").strip()
    try:
        listing = await client.list_files(workspace, prefix=prefix, limit=limit)
    except SandboxError as exc:
        raise sandbox_tool_error(exc) from exc
    items = listing.get("items") or []
    usage = listing.get("usage") or {}
    settings = load_settings()
    return {
        "files": [file_row(item) for item in items],
        "count": len(items),
        "total": listing.get("total", len(items)),
        "space_used": readable_size(usage.get("bytes")),
        "space_limit": f"{settings.disk_quota_mb}MB",
    }


async def delete_workspace_file(
    args: dict[str, Any], client: SandboxClient, workspace: str
) -> tuple[str, int]:
    """Delete an exact relative file in the caller's already authorized workspace."""
    path = tool_file_path(args.get("path"))
    try:
        result = await client.delete_file(workspace, path)
    except SandboxError as exc:
        raise sandbox_tool_error(exc) from exc
    return path, int(result.get("removed") or 0)


async def _delete_file(args: dict[str, Any], context: ToolExecutionContext) -> ToolHandlerResult:
    path, removed = await delete_workspace_file(
        args, SandboxClient(), workspace_for_group(context.group_id)
    )
    if removed:
        from ..sandbox_inbox_store import forget_paths

        forget_paths(context.group_id, {path})
    return ToolHandlerResult(
        {"deleted": f"{SANDBOX_REF_PREFIX}{path}", "files_removed": removed},
        refund_quota=removed == 0,
    )


async def _info(context: ToolExecutionContext) -> dict[str, Any]:
    settings = load_settings()
    health, error = await cached_health()
    payload: dict[str, Any] = {
        "available": error is None and health is not None,
        "language": "Python 3（run_python）",
        "network": network_status(health, enabled=settings.group_network),
        "limits": {
            "timeout": f"{settings.timeout_seconds}s",
            "memory": f"{settings.memory_mb}MB",
            "workspace": f"{settings.disk_quota_mb}MB",
        },
        "quota": quota_status(context.group_id, context.actor_user_id),
        "tips": [
            "工作区是本群专用的持久目录，相对路径读写即可，文件下次还在",
            "群成员发的图片/文件/语音会放进 inbox/（自动或用 import_attachments），代码里直接读 inbox/文件名",
            "matplotlib 已配好中文字体；plt.show() 会自动存成 PNG 并在 files 里返回",
            "最后一行写表达式会像 notebook 一样显示结果",
            "作曲：from yawnkit import music; music.Song(bpm=100).track('C4 E4 G4:2', instrument='piano').save('song.wav')",
            "表格：from yawnkit import files; files.save_table(df, '结果.xlsx')",
        ],
    }
    if health is not None:
        payload["python"] = health.get("python")
        if supports_language(health, "shell"):
            payload["language"] += " 和 bash 终端（run_shell）"
            payload["tips"].append("run_shell 可查看和整理文件，每次运行都从工作区根目录开始。")
        payload["libraries"] = [
            f"{item.get('name')} {item.get('version')}" for item in health.get("packages") or []
        ]
    elif error is not None:
        payload["reason"] = str(error)
    return payload


async def _require_open(context: ToolExecutionContext) -> None:
    """文件类工具也受开放范围约束：关掉沙箱后模型不能再翻看或删除工作区。"""

    settings = load_settings()
    if not settings.enabled or not settings.group_open(context.group_id):
        raise sandbox_tool_error(SandboxPolicyError("sandbox_closed", "本群没有开放代码沙箱"))
    if settings.admin_only and not await context.actor_is_admin():
        raise sandbox_tool_error(
            SandboxPolicyError("actor_not_admin", "本群的代码沙箱仅限群主或管理员使用")
        )


async def handle(name: str, args: dict[str, Any], context: ToolExecutionContext) -> ToolHandlerResult:
    if name in {"list_sandbox_files", "read_sandbox_file", "delete_sandbox_file"}:
        await _require_open(context)
    if name in {"run_python", "run_shell"}:
        language, field = ("python", "code") if name == "run_python" else ("shell", "command")
        result = await _execute(str(args.get(field) or ""), language=language, args=args, context=context)
        return ToolHandlerResult(result)
    if name == "list_sandbox_files":
        return ToolHandlerResult(await list_workspace_files(args, SandboxClient(), workspace_for_group(context.group_id)))
    if name == "read_sandbox_file":
        return ToolHandlerResult(await read_workspace_file(args, SandboxClient(), workspace_for_group(context.group_id)))
    if name == "delete_sandbox_file":
        return await _delete_file(args, context)
    if name == "sandbox_info":
        return ToolHandlerResult(await _info(context))
    raise ValueError(f"未知工具: {name}")


__all__ = ["NAMES", "handle", "list_workspace_files"]
