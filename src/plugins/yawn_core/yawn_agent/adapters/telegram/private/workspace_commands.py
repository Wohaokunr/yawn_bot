# ruff: noqa: TID252
"""Owner-requested access to the original private computer without a model turn."""

from __future__ import annotations

from secrets import token_urlsafe
from time import monotonic
from typing import TYPE_CHECKING

from src.plugins.yawn_core.yawn_agent.private.computer import (
    computer_status,
    delete_confirmed_telegram_file,
    execute_computer_tool,
    read_confirmed_telegram_text,
    telegram_inbox_scope,
)
from src.plugins.yawn_core.yawn_agent.sandbox.client import SandboxClient, SandboxError
from src.plugins.yawn_core.yawn_agent.sandbox.policy import (
    SandboxPolicyError,
    load_settings,
    require_offline_private_runner,
)
from src.plugins.yawn_core.yawn_agent.sandbox.refs import (
    SANDBOX_REF_PREFIX,
    parse_sandbox_ref,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ERROR_UPSTREAM, ToolError

from ..workspace_metadata import (
    folder_path,
    keyword_ok,
    workspace_rows,
    workspace_space,
)
from .file_organizer import OPERATIONS, valid_organizer_request

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .history import TelegramTextHistoryKey

COMMAND = "/虚拟电脑"
HELP = (
    "用法：/虚拟电脑 状态、/虚拟电脑 目录、"
    "/虚拟电脑 目录 sandbox:out/子目录、/虚拟电脑 搜索 关键词、/虚拟电脑 空间、"
    "/虚拟电脑 预览 sandbox:inbox/文件.txt、/虚拟电脑 取文件 sandbox:文件路径、"
    "/虚拟电脑 删除 sandbox:文件路径。删除前需要确认。"
    "可先用 /虚拟电脑 新建目录 sandbox:out/资料。"
    "整理单个文件：/虚拟电脑 复制 sandbox:inbox/原件 -> sandbox:out/新名字；"
    "复制可每行一对，最多 4 份合计 4 MiB；移动和改名一次一个，改名仅限 out/。"
    "收到预览后再确认。"
)
_pending: dict[TelegramTextHistoryKey, tuple[str, str, float]] = {}
_CONFIRM_TTL = 120
_TOKEN_LENGTH = 16


def is_workspace_command(text: str) -> bool:
    return text.split(maxsplit=1)[:1] == [COMMAND]


def workspace_command(text: str) -> tuple[str, str] | None:  # noqa: C901, PLR0911
    cmd = text.split(maxsplit=2)
    if not cmd or cmd[0] != COMMAND:
        return None
    if len(cmd) == 1:
        return "状态", ""
    action = cmd[1]
    if action in OPERATIONS:
        arg = cmd[2] if len(cmd) == 3 else ""  # noqa: PLR2004
        return (action, arg) if valid_organizer_request(action, arg) else None
    if action in {"状态", "目录", "空间"} and len(cmd) == 2:  # noqa: PLR2004 - command arity
        return action, ""
    if len(cmd) == 3 and action in {"目录", "搜索"}:  # noqa: PLR2004
        if action == "目录":
            folder = folder_path(cmd[2])
            return (action, folder) if folder else None
        return (action, cmd[2]) if keyword_ok(cmd[2]) else None
    if action == "确认删除" and len(cmd) == 3 and len(cmd[2]) == _TOKEN_LENGTH:  # noqa: PLR2004
        return action, cmd[2]
    if action not in {"预览", "取文件", "删除"} or len(cmd) != 3:  # noqa: PLR2004
        return None
    ref = cmd[2]
    if not ref.startswith(SANDBOX_REF_PREFIX) or not ref.isprintable():
        return None
    try:
        path = parse_sandbox_ref(ref)
    except ValueError:
        return None
    if ref != f"{SANDBOX_REF_PREFIX}{path}" or any(
        part.startswith(".") for part in path.split("/")
    ):
        return None
    return action, ref


async def _browse(
    action: str,
    value: str,
    scope: TelegramTextHistoryKey,
    current: Callable[[], Awaitable[bool]],
) -> str:
    if not await current() or not (await computer_status())[0]:
        return "本轮未获准查看私聊工作区。"
    client = SandboxClient()
    try:
        await require_offline_private_runner(client)
    except (SandboxPolicyError, SandboxError):
        return "未能确认离线工作区。"
    workspace = telegram_inbox_scope(scope)
    if action == "空间":
        usage = await workspace_space(
            client, workspace, current, load_settings().private_disk_quota_mb
        )
        return (
            f"本人私聊工作区：{usage['file_count']} 个文件，已用 {usage['used']}，"
            f"配额 {usage['total']}，剩余 {usage.get('free') or '0B'}。"
        )
    result = await workspace_rows(
        client,
        workspace,
        current,
        folder=value if action == "目录" else "",
        needle=value if action == "搜索" else "",
    )
    lines = [f"{row['ref']}（{row['size']}）" for row in result["files"]]
    intro = "此目录直属文件" if action == "目录" else "收件箱和产物中的匹配文件"
    if result["truncated"]:
        intro += "（仅显示部分结果，未列出不代表不存在）"
    return "\n".join([f"{intro}：{len(lines)} 项。", *lines])


async def workspace_view(
    action: str,
    ref: str,
    scope: TelegramTextHistoryKey,
    *,
    current: Callable[[], Awaitable[bool]],
) -> str:
    try:
        if action in {"空间", "搜索"} or (action == "目录" and ref):
            return await _browse(action, ref, scope, current)
        if action == "预览":
            excerpt = await read_confirmed_telegram_text(scope, ref, current=current)
            text = excerpt["content"][:1800]
            if excerpt["truncated"] or text != excerpt["content"]:
                text += "\n（仅显示开头；原样下载请用「取文件」。）"
            return text or "文件为空。"
        result = await execute_computer_tool(
            "computer_files",
            {"action": "list" if action == "目录" else "info"},
            telegram_scope=scope,
            before_attempt=current,
        )
    except ToolError as exc:
        return str(exc)
    if action == "状态":
        return "你的虚拟电脑可用。" if result["available"] else "你的虚拟电脑暂不可用。"
    lines = [
        ref
        for row in result["files"]
        if isinstance(ref := row.get("ref"), str)
        and workspace_command(f"{COMMAND} 取文件 {ref}") is not None
    ][:6]
    if not lines:
        return "当前私聊工作区没有可显示的文件。"
    head = f"工作区共 {result['total']} 个文件，显示 {len(lines)} 个："
    return "\n".join([head, *lines])


async def workspace_delete(
    action: str,
    argument: str,
    scope: TelegramTextHistoryKey,
    *,
    current: Callable[[], Awaitable[bool]],
    reply: Callable[[str], Awaitable[tuple[str, ...] | None]],
) -> tuple[str, ...] | None:
    now = monotonic()
    for expired in [key for key, row in _pending.items() if row[2] <= now]:
        _pending.pop(expired, None)
    if not await current():
        _pending.pop(scope, None)
        return None
    if action == "删除":
        token = token_urlsafe(12)
        _pending.pop(scope, None)
        sent = await reply(
            f"将永久删除你的虚拟电脑文件 {argument}。不会删除目录。\n"
            f"两分钟内发送：{COMMAND} 确认删除 {token}"
        )
        if sent and sent[0].isdigit() and int(sent[0]) > 0:
            _pending[scope] = token, argument, monotonic() + _CONFIRM_TTL
        return sent

    proposal = _pending.get(scope)
    if proposal is None or proposal[0] != argument or proposal[2] <= monotonic():
        return await reply("删除确认无效或已过期，请重新指定文件。")
    _pending.pop(scope, None)
    try:
        removed = await delete_confirmed_telegram_file(
            scope,
            proposal[1],
            current=current,
        )
    except ToolError as exc:
        if exc.code != ERROR_UPSTREAM:
            return await reply(str(exc))
        removed = False
    return await reply(
        f"已删除 {proposal[1]}。"
        if removed
        else "未确认文件已删除。请查目录，不会自动重试。"
    )
