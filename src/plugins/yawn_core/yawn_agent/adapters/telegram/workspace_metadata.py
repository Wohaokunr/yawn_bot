# ruff: noqa: TID252
"""Read-only QQ runner projections for a single already-bound TG workspace."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...sandbox.client import SandboxError
from ...sandbox.output import file_row
from ...sandbox.refs import SANDBOX_REF_PREFIX, parse_sandbox_ref
from ...tools.args import ERROR_PERMISSION, ERROR_UPSTREAM, ToolError
from ...tools.handlers.files import file_space_summary

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ...sandbox.client import SandboxClient

_PAGE = 1000  # Maximum metadata page of the existing runner.
_MAX_FOLDER = 200  # list_sandbox_files schema
_MAX_NEEDLE = 80  # name_contains runner bound


def _visible(path: object) -> bool:
    if not isinstance(path, str) or not path or not path.isprintable():
        return False
    try:
        normalized = parse_sandbox_ref(path)
    except ValueError:
        return False
    return (
        normalized == path
        and path.partition("/")[0] in {"inbox", "out"}
        and not any(part.startswith(".") for part in path.split("/"))
    )


def folder_path(ref: str) -> str | None:
    path = ref.removeprefix(SANDBOX_REF_PREFIX).removesuffix("/")
    if (
        ref.startswith(SANDBOX_REF_PREFIX)
        and len(path) <= _MAX_FOLDER
        and _visible(path)
    ):
        return path
    return None


def keyword_ok(value: str) -> bool:
    return (
        0 < len(value) <= _MAX_NEEDLE
        and value.isprintable()
        and "/" not in value
        and "\\" not in value
        and value.strip() == value
    )


def _unavailable() -> ToolError:
    return ToolError("未能确认工作区元数据。", code=ERROR_UPSTREAM)


async def _metadata(
    client: SandboxClient,
    workspace: str,
    current: Callable[[], Awaitable[bool]],
    **options: Any,
) -> dict[str, Any]:
    if not await current():
        raise ToolError("本轮未获准查看工作区。", code=ERROR_PERMISSION)
    try:
        response = await client.list_files(workspace, **options)
    except SandboxError:
        raise _unavailable() from None
    if not await current():
        raise ToolError("本轮未获准查看工作区。", code=ERROR_PERMISSION)
    if not isinstance(response, dict):
        raise _unavailable()
    return response


async def workspace_space(
    client: SandboxClient,
    workspace: str,
    current: Callable[[], Awaitable[bool]],
    quota_mb: int,
) -> dict[str, Any]:
    # Usage is computed by the QQ store (including sparse file allocation).
    # Do not pass through the incidental first item's name or content.
    usage = (await _metadata(client, workspace, current, limit=1)).get("usage")
    if not isinstance(usage, dict) or not all(
        type(usage.get(k)) is int and usage[k] >= 0 for k in ("bytes", "files")
    ):
        raise _unavailable()
    return file_space_summary(
        {
            "file_count": usage["files"],
            "used_space": usage["bytes"],
            "total_space": quota_mb * 1024 * 1024,
        }
    )


async def workspace_rows(
    client: SandboxClient,
    workspace: str,
    current: Callable[[], Awaitable[bool]],
    *,
    folder: str = "",
    needle: str = "",
) -> dict[str, Any]:
    """Exact directory or explicit filename search. Never trust prefix-only runners."""
    if (
        (folder and not _visible(folder))
        or (needle and not keyword_ok(needle))
        or not (bool(folder) ^ bool(needle))
    ):
        raise _unavailable()
    response = await _metadata(
        client,
        workspace,
        current,
        prefix=folder + "/" if folder else "",
        limit=_PAGE,
        direct=bool(folder),
        name_contains=needle,
    )
    items = response.get("items")
    total = response.get("total")
    if not isinstance(items, list) or type(total) is not int or total < len(items):
        raise _unavailable()
    limit = 12
    budget = 3000
    rows = []
    for item in items[:_PAGE]:
        if not isinstance(item, dict) or not _visible(item.get("path")):
            continue
        parent, _, name = item["path"].rpartition("/")
        if (
            not parent
            or (folder and parent != folder)
            or needle.casefold() not in name.casefold()
        ):
            continue
        # Project only a validated reference and size; no untrusted kind/created fields.
        if type(item.get("size")) is not int or item["size"] < 0:
            raise _unavailable()
        row = file_row({"path": item["path"], "size": item["size"]})
        budget -= len(row["ref"]) + len(row["size"]) + 4
        if budget < 0:
            break
        rows.append({"ref": row["ref"], "size": row["size"]})
    return {
        "files": rows[:limit],
        "count": len(rows),
        "truncated": (
            budget < 0
            or response.get("scan_complete") is not True
            or total > min(_PAGE, len(items))
            or len(rows) > limit
        ),
    }
