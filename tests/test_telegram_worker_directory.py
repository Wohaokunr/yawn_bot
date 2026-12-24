"""Real QQ worker / scoped computer executor; only model and runner are synthetic."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from openai.types.chat import ChatCompletionMessage
from test_platform_identity import platform
from test_telegram_private_background_tasks import _project_message
from test_telegram_private_sticker_command import _scope

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["platform"]

_FOLDER = "out/报告/"
_TEXT = '后台用工具[computer] 清点：{"action":"list","prefix":"out/报告/"}'
_SUMMARY = "看到了归档样本。"


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
@pytest.mark.parametrize("project", [False, True])
@pytest.mark.parametrize("revoke", [False, True])
async def test_directory_grant_through_worker(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    project: bool,
    revoke: bool,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        computer as private_computer,
    )
    from src.plugins.yawn_core.yawn_agent.private import (
        tasks as private_tasks,
    )
    from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

    scope = _scope("39")
    current, allowed = AsyncMock(return_value=True), AsyncMock(return_value=True)
    calls = []

    async def listing(_client: Any, workspace: str, *, prefix: str, limit: int) -> Any:
        assert workspace == private_computer.telegram_inbox_scope(scope)
        assert prefix == _FOLDER and limit == 40  # noqa: PLR2004
        calls.append(prefix)
        if revoke:
            allowed.return_value = False
        return {
            "total": 3,
            "items": [
                {"path": "out/报告/归档.bin", "size": 32},
                {"path": "out/报告草案/不应看到.txt", "size": 78},
                {"path": "out/报告/../私人信息.txt", "size": 99},
            ],
        }

    monkeypatch.setattr(private_computer.SandboxClient, "list_files", listing)
    monkeypatch.setattr(
        private_computer, "computer_status", AsyncMock(return_value=(True, ""))
    )
    monkeypatch.setattr(private_computer, "_ensure_open", lambda: None)

    async def complete(messages: Any, tools: Any, **_options: Any) -> Any:
        assert "不应看到" not in str(messages) and "私人信息" not in str(messages)
        offered = {t["function"]["name"]: t["function"] for t in tools}
        assert not {"run_code", "web_search", "computer_do", "web_fetch"}.intersection(
            offered
        )
        if "computer_files" not in offered:
            assert "归档样本" in str(messages)
            return ChatCompletionMessage(role="assistant", content=_SUMMARY)
        properties = offered["computer_files"]["parameters"]["properties"]
        assert properties.keys() == {"action", "prefix"}
        assert properties["prefix"]["enum"] == [_FOLDER] and properties["action"][
            "enum"
        ] == ["list"]
        if messages[-1]["role"] == "tool":
            wrong, exact = (json.loads(row["content"]) for row in messages[-2:])
            assert not wrong["ok"] and exact["ok"]
            assert "未列出" in exact["result"]["coverage"]
            (item,) = exact["result"]["files"]
            assert item.keys() == {"name", "size"} and item["name"] == "归档.bin"
            return ChatCompletionMessage(role="assistant", content=_SUMMARY)
        return ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": "computer_files",
                            "arguments": json.dumps(
                                {"action": "list", "prefix": folder}
                            ),
                        },
                    }
                    for cid, folder in (("wrong", "out/"), ("exact", _FOLDER))
                ],
            }
        )

    text = (
        _project_message(
            [
                {
                    "name": "清点",
                    "goal": "找出归档",
                    "tools": ["computer"],
                    "computer_action": "list",
                    "prefix": _FOLDER,
                },
                {"name": "整理", "goal": "汇总结果", "depends_on": ["清点"]},
            ]
        )
        if project
        else _TEXT
    )
    inbox = background_tasks.DateTaskInbox(
        tmp_path,
        scope,
        10,
        text,
        datetime.now(timezone.utc),
        current,
        complete=complete,
        workspace_allowed=allowed,
    )
    args = (
        {"goal": "整理原文"}
        if project
        else {"goal": "清点", "tools": ["computer_files"]}
    )
    await inbox.propose(args)
    assert (
        inbox.preview and _FOLDER in inbox.preview and "文件名和大小" in inbox.preview
    )
    confirm = replace(inbox, text=inbox.preview.split("发送：")[1], source=11)
    allowed.return_value = False
    assert "没有可确认" in await confirm.confirm()
    allowed.return_value = True
    assert "已排队" in await confirm.confirm()
    await asyncio.wait_for(asyncio.gather(*private_tasks._running.values()), 4)
    assert calls == [_FOLDER]
    result = replace(inbox, text="/后台任务 结果 t1", source=12)
    if not revoke:
        assert _SUMMARY in await result.command()
    else:
        allowed.return_value = True
        assert _SUMMARY not in await result.command()
    assert _SUMMARY not in str(await inbox.manage({"action": "list"}))
    with pytest.raises(ToolError, match="工作区"):
        await inbox.manage({"action": "result", "id": "t1"})
    allowed.return_value = False
    assert _SUMMARY not in await result.command()


@pytest.mark.asyncio
@pytest.mark.usefixtures("platform")
async def test_directory_is_explicit_and_never_a_scheduled_grant(
    tmp_path: Path,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram import file_grants
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        background_tasks as bg,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import worker_tools

    current = AsyncMock(return_value=True)
    complete = AsyncMock(
        return_value=ChatCompletionMessage(role="assistant", content="未查询")
    )
    inbox = bg.DateTaskInbox(
        tmp_path,
        _scope("40"),
        1,
        "",
        datetime.now(timezone.utc),
        current,
        complete=complete,
        workspace_allowed=current,
    )
    for folder in (
        "全部",
        "",
        "out/..",
        "out//",
        "/out",
        "inbox/../out",
        "out\\a",
        True,
    ):
        assert worker_tools.directory_grant(folder) is None
    mixed = _project_message(
        [
            {
                "name": "目录",
                "goal": "列出",
                "tools": ["computer"],
                "computer_action": "list",
                "prefix": _FOLDER,
            },
            {"name": "联网", "goal": "查询", "tools": ["web_search"], "query": "天气"},
        ]
    )
    assert replace(inbox, text=mixed).goal is None
    assert (
        file_grants.parse_scoped_computer_grant(
            json.dumps({"action": "list", "prefix": _FOLDER})
        )
        is None
    )
    assert not replace(
        inbox, text=_TEXT.replace("[computer]", "[computer_files]")
    ).list_directory
    assert (
        await bg.run_scheduled_text_worker(
            inbox,
            title="状态",
            goal="只查状态",
            toolsets=("computer_files",),
        )
        is None
    )
    complete.assert_awaited()
    schemas = {
        t["function"]["name"]: t["function"] for t in complete.await_args.args[1]
    }
    assert schemas["computer_files"]["parameters"]["properties"]["action"]["enum"] == [
        "info"
    ]
