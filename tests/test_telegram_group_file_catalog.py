# ruff: noqa: PLR2004
"""Drive the TG group's original QQ file tools using only synthetic local stores."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from nonebot import message as nb_message
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_sandbox_runner import service
from test_telegram_group_agent_schedule import _message
from test_telegram_group_capture import capture_db
from test_telegram_group_media_computer_ports import _health
from test_telegram_group_transport import (
    GROUP_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_shared_todo import _call, _proposal
from test_telegram_private_transport import TELEGRAM_ID, core, request_adapter

__all__ = ["capture_db", "core", "service"]


@pytest_asyncio.fixture
async def catalog(  # noqa: C901, PLR0915 - actual scoped receiver, database and QQ file store
    capture_db: Any,
    service: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as entry,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        file_proposals as proposals,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        media_computer_ports as media,
    )
    from src.plugins.yawn_core.yawn_agent.group import (
        dialogue,
    )

    _, db, models, _ = capture_db
    config = await db.get(models["GroupAgentConfig"], -8)
    config.tool_allowlist = ["send_file"]
    config.admin_tool_daily_limit = 3
    await db.commit()
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    monkeypatch.setattr(entry, "get_session", factory)
    monkeypatch.setattr(proposals, "get_session", factory)
    monkeypatch.setattr(proposals, "_pending", {})
    adapter_type, bot = _bot()
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _: ("disabled", "admin")
    )
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_READ_TOOLS", "1")
    monkeypatch.setenv(media.SANDBOX, "1")
    monkeypatch.setenv(media.SANDBOX_FILE_PROPOSALS, "1")
    monkeypatch.setenv("AGENT_SANDBOX_URL", "unix:///synthetic-unused.sock")
    monkeypatch.setattr(
        media.sandbox_policy, "load_settings", media.sandbox_policy.SandboxSettings
    )
    own = media.group_actor_workspace(
        600,
        GROUP_ID,
        TELEGRAM_ID,
        bot_key=-4,
        room_key=-8,
        actor_key=-5,
    )
    other_actor = media.group_actor_workspace(
        600,
        GROUP_ID,
        301,
        bot_key=-4,
        room_key=-8,
        actor_key=-3,
    )
    name = "课程-REPORT.qspec"
    payload = b"\x00\x81not text\xfe\x01"
    source = "inbox/" + name
    h = SimpleNamespace(
        role="administrator",
        api=[],
        sent=[],
        uploads=[],
        reads=[],
        lookups=[],
        observed=[],
        propose=None,
        after_result=None,
        after_lookup=None,
        no_filters=False,
        payload=payload,
        own=own,
        other=other_actor,
        source=source,
        name=name,
        result_text=None,
        bot=bot,
        db=db,
        config=config,
        counter=1000,
    )
    for ws, rows in (
        (
            own,
            [
                (source, payload),
                ("inbox/index.md", b"foamy"),
                ("out/report.old", b"old"),
                ("out/nested/REPORT.private", b"sub"),
                ("out-other/REPORT.private", b"sibling"),
            ],
        ),
        (other_actor, [("inbox/report.other", b"other member")]),
        (
            media.group_actor_workspace(
                600, -9999, TELEGRAM_ID, bot_key=-4, room_key=-7, actor_key=-5
            ),
            [("inbox/report.otherroom", b"room")],
        ),
        (
            media.group_actor_workspace(
                601, GROUP_ID, TELEGRAM_ID, bot_key=-7, room_key=-8, actor_key=-5
            ),
            [("inbox/report.otherbot", b"bot")],
        ),
        ("g1001", [("inbox/report.qq", b"qq")]),
    ):
        for path, body in rows:
            service.write_file(ws, {"path": path}, body)

    async def local_runner(
        _self: Any,
        method: str,
        path: str,
        **options: Any,
    ) -> Any:
        if path == "/health":
            features = ["network_policy", "confirmed_file_transfer"]
            return {**_health(), "features": features}
        if method == "POST":
            assert path.startswith(f"/workspaces/{own}/")
            if path.endswith("/mkdir"):
                return service.make_dir(own, options["json_body"])
            assert path.endswith("/regular-file-transfer")
            return service.transfer_regular_file(own, options["json_body"])
        assert method == "GET"
        _, prefix, workspace, action = path.split("/")
        assert prefix == "workspaces" and workspace in {own, other_actor}
        args = {k: str(v) for k, v in options["params"].items() if v is not None}
        if action == "files":
            h.lookups.append((workspace, args))
            query = (
                {k: v for k, v in args.items() if k in {"prefix", "limit"}}
                if h.no_filters
                else args
            )
            data = service.workspace_files(workspace, query)
            if h.after_lookup:
                h.after_lookup()
            return data
        assert action == "file"
        h.reads.append((workspace, args["path"]))
        body, mime, kind = service.read_file(workspace, args)
        return SimpleNamespace(
            content=body, headers={"Content-Type": mime, "X-File-Kind": kind}
        )

    monkeypatch.setattr(media.SandboxClient, "_request", local_runner)

    async def transport(req: Request) -> Response:
        api = req.url.path.rsplit("/", 1)[-1]
        h.api.append(api)
        if api == "getChatMember":
            data = req.json
            assert isinstance(data, dict) and int(data["chat_id"]) == GROUP_ID
            result = _get_member_payload(h.role, int(data["user_id"]))
        else:
            h.counter += 1
            result = _group_update("答复")["message"]
            result["message_id"] = h.counter
            result["from"].update(id=600, is_bot=True)
            if api == "sendMessage":
                data = req.json
                assert isinstance(data, dict) and int(data["chat_id"]) == GROUP_ID
                result["text"] = data["text"]
                h.sent.append((h.counter, data["text"]))
            else:
                assert api == "sendDocument" and req.data is not None
                assert req.data["chat_id"] == str(GROUP_ID)
                h.uploads.append(req.files)
                result.pop("text", None)
                result["document"] = {
                    "file_id": "synthetic-receipt",
                    "file_unique_id": "s",
                }
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    monkeypatch.setattr(adapter_type, "request", request_adapter(transport))

    async def completion(
        messages: Any, tools: Any, **_: Any
    ) -> LLMToolCompletionResult:
        assert h.propose is not None
        tool, args = h.propose
        received = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if not received:
            names = {t["function"]["name"] for t in tools}
            if tool in {
                "list_group_files",
                "search_group_files",
                "list_sandbox_files",
                "get_group_file_space",
            }:
                assert names == {tool}  # No fallback history, contents or global tools.
            else:
                assert names == {"send_file"}
            reply = _proposal(_call("file", tool, args))
        else:
            h.observed.append(received[-1])
            if h.after_result:
                h.after_result()
            reply = ChatCompletionMessage(
                role="assistant", content=h.result_text or "查询完毕。"
            )
        return LLMToolCompletionResult(reply, "stop", None, None, None, None, "ok", 0)

    monkeypatch.setattr(dialogue, "complete_with_tools_result", completion)

    async def run(request: str, tool: str, args: dict[str, Any], **fields: Any) -> None:
        h.propose = (tool, args)
        await bot.handle_event(_message("小助手，" + request, **fields))

    h.run = run
    return h


@pytest.mark.asyncio
async def test_registered_discovery_directory_selection_and_confirmed_original(
    catalog: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as entry,
    )

    h = catalog
    # Even a Bot with history enabled must not read history for a catalog turn.
    with monkeypatch.context() as isolated:
        isolated.setenv("TELEGRAM_GROUP_AGENT_CONTEXT", "1")
        no_history = AsyncMock(side_effect=AssertionError("not a source of files"))
        isolated.setattr(entry, "telegram_group_text_context", no_history)
        await h.run("列出我在本群的文件", "list_group_files", {})
        assert {f["folder_id"] for f in h.observed[-1]["result"]["folders"]} == {
            "inbox",
            "out",
        }
        assert not h.observed[-1]["result"]["files"]
        assert [args["limit"] for _, args in h.lookups] == ["1", "1"]
        await h.run(
            "列出我在本群的文件：收件箱", "list_group_files", {"folder_id": "inbox"}
        )
        files = h.observed[-1]["result"]["files"]
        assert {f["name"] for f in files} == {h.name, "index.md"}
        assert all("modified" in f and "upload_time" not in f for f in files)
        await h.run("搜索我在本群的文件：out", "search_group_files", {"keyword": "out"})
        folders = h.observed[-1]["result"]
        assert not folders["files"] and [
            f["folder_id"] for f in folders["folders"]
        ] == ["out"]
        await h.run(
            "搜索我在本群的文件（最多3项）：rePort",
            "search_group_files",
            {"keyword": "rePort", "limit": 3},
        )
        items = h.observed[-1]["result"]
        assert items["count"] == 2 and not items["truncated"]
        assert {f["name"] for f in items["files"]} == {h.name, "report.old"}
        assert not h.reads and not h.uploads
        assert "space_used" not in items
        no_history.assert_not_awaited()

    chosen = next(f["file_id"] for f in items["files"] if f["name"] == h.name)
    assert chosen == "sandbox:" + h.source
    await h.run("发送文件：" + chosen, "send_file", {"file": chosen, "name": h.name})
    receipt = next(
        n for n, text in h.sent if "群文件发送提案" in text and chosen in text
    )
    assert h.uploads == [] and h.reads == [(h.own, h.source)]
    for forged in (
        _message("/群电脑 确认", receipt=receipt, uid=301),
        _message("/群电脑 确认", receipt=receipt, room=-9999),
        _message("/群电脑 确认", receipt=receipt, author=601),
        _message("/群电脑 确认", receipt=receipt, forwarded=True),
    ):
        await h.bot.handle_event(forged)
    assert not h.uploads and len(h.reads) == 1
    await h.bot.handle_event(_message("/群电脑 确认", receipt=receipt))
    assert h.reads == [(h.own, h.source)] * 2
    upload = "upload0_" + h.name
    assert h.uploads == [[(upload, (upload, h.payload, None))]]
    await h.bot.handle_event(_message("/群电脑 确认", receipt=receipt))
    assert len(h.uploads) == 1


@pytest.mark.asyncio
async def test_bound_subject_keyword_and_folder_even_on_older_runners(
    catalog: Any,
) -> None:
    h = catalog
    h.no_filters = True
    await h.run(
        "搜索我在本群的文件：report",
        "search_group_files",
        {"keyword": "report"},
        uid=301,
    )
    assert [f["name"] for f in h.observed[-1]["result"]["files"]] == ["report.other"]
    assert all(ws == h.other for ws, _ in h.lookups)
    await h.run(
        "搜索我在本群的文件：report", "search_group_files", {"keyword": "report"}
    )
    assert {f["name"] for f in h.observed[-1]["result"]["files"]} == {
        h.name,
        "report.old",
    }
    assert h.observed[-1]["result"]["truncated"]  # Old runner cannot certify its scan.
    n = len(h.lookups)
    await h.run(
        "搜索我在本群的文件：report", "search_group_files", {"keyword": "index"}
    )
    assert not h.observed[-1]["ok"] and len(h.lookups) == n
    await h.run("列出我在本群的文件：产物", "list_group_files", {"folder_id": "inbox"})
    assert not h.observed[-1]["ok"] and len(h.lookups) == n
    await h.run("列出我在本群的文件", "list_group_files", {}, forwarded=True)
    assert len(h.lookups) == n and not h.reads


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["read", "reply"])
async def test_revocation_before_result_or_native_delivery(
    catalog: Any,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    h = catalog

    def revoke() -> None:
        monkeypatch.delenv("TELEGRAM_GROUP_AGENT_SANDBOX", raising=False)

    if when == "read":
        h.after_lookup = revoke
    else:
        h.after_result = revoke
    h.result_text = "包含检索元数据的敏感答复"
    await h.run(
        "搜索我在本群的文件：report", "search_group_files", {"keyword": "report"}
    )
    assert h.lookups and not h.reads and not h.uploads
    if when == "read":
        assert len(h.lookups) == 1
        assert not any("课程" in str(receipt) for receipt in h.observed)
    else:
        assert h.observed and h.name in str(h.observed[-1])
    assert not any(h.result_text in text for _, text in h.sent)


@pytest.mark.asyncio
async def test_admin_only_revocation_and_invalid_folder_never_look_into_history(
    catalog: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as entry,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        media_computer_ports as media,
    )

    h = catalog
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_CONTEXT", "1")
    history = AsyncMock(side_effect=AssertionError("not a file source"))
    monkeypatch.setattr(entry, "telegram_group_text_context", history)
    monkeypatch.setattr(
        media.sandbox_policy,
        "load_settings",
        lambda: media.sandbox_policy.SandboxSettings(admin_only=True),
    )
    h.role = "member"
    await h.run(
        "列出我在本群的文件：收件箱", "list_group_files", {"folder_id": "inbox"}
    )
    assert not h.lookups and not h.observed and "未开放" in h.sent[-1][1]
    h.role = "creator"
    await h.run("列出我在本群的文件：out/../", "list_group_files", {})
    assert not h.lookups and not h.observed and "用法" in h.sent[-1][1]
    h.result_text = "不应该发出的文件名"
    h.after_result = lambda: setattr(h, "role", "member")
    await h.run(
        "搜索我在本群的文件：report", "search_group_files", {"keyword": "report"}
    )
    assert h.observed[-1]["result"]["count"] == 2
    assert all(h.result_text not in text for _, text in h.sent)
    history.assert_not_awaited()


def test_original_runner_filters_before_page_and_never_confuses_sibling(
    service: Any,
) -> None:
    workspace = "tggrexample"
    for path in (
        "inbox/older.Special",
        "inbox/new.txt",
        "inbox2/older.Special",
        "inbox/folder/older.Special",
    ):
        service.write_file(workspace, {"path": path}, b"data")
    query = {"prefix": "inbox/", "direct": "1", "name_contains": "sPeC", "limit": "1"}
    listing = service.workspace_files(workspace, query)
    assert listing["total"] == 1
    assert [item["path"] for item in listing["items"]] == ["inbox/older.Special"]
    original = service.workspace_files(workspace, {"prefix": "inbox", "limit": "10"})
    assert (
        original["total"] == 4
    )  # QQ's existing recursive prefix behavior is unchanged.


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_registered_personal_space_and_exact_nested_folders(
    catalog: Any,
    *,
    legacy: bool,
) -> None:
    h = catalog
    h.no_filters = legacy
    await h.run("查看我在本群的文件空间", "get_group_file_space", {})
    usage = h.observed[-1]["result"]
    assert usage["file_count"] == 5
    assert usage["free"] and usage["used"] and usage["total"]
    assert "不是群共享盘" in usage["scope"] and "report" not in str(usage).lower()
    await h.run(
        "搜索我在本群的文件【收件箱】（最多3项）：report",
        "search_group_files",
        {"keyword": "report", "limit": 3},
    )
    assert [row["name"] for row in h.observed[-1]["result"]["files"]] == [h.name]
    assert [args.get("prefix") for _, args in h.lookups] == [None, "inbox/"]
    await h.run(
        "列出我在本群的电脑目录：sandbox:out/nested/",
        "list_sandbox_files",
        {"prefix": "out/nested"},
    )
    exact = h.observed[-1]["result"]
    assert exact["files"] == [
        {"ref": "sandbox:out/nested/REPORT.private", "size": "3B"}
    ]
    assert exact["truncated"] is legacy
    count = len(h.lookups)
    await h.run(
        "列出我在本群的电脑目录：sandbox:out/nested",
        "list_sandbox_files",
        {"prefix": "out"},
    )
    assert not h.observed[-1]["ok"] and len(h.lookups) == count
    await h.run(
        "列出我在本群的电脑目录：sandbox:out/../inbox",
        "list_sandbox_files",
        {},
    )
    assert "用法" in h.sent[-1][1] and len(h.lookups) == count
    assert all(ws == h.own for ws, _ in h.lookups) and not h.reads and not h.uploads


@pytest.mark.asyncio
async def test_own_nested_file_transfer_requires_live_admin_and_preview(
    catalog: Any,
    service: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.private import (
        file_organizer as organizer,
    )
    from src.plugins.yawn_core.yawn_agent.sandbox import policy as sandbox_policy

    h = catalog
    monkeypatch.setattr(organizer, "load_settings", sandbox_policy.load_settings)
    reservation = SimpleNamespace(settings=sandbox_policy.load_settings())
    reserve = AsyncMock(return_value=reservation)
    monkeypatch.setattr(organizer, "reserve_run", reserve)
    for request, label in (
        ("新建目录 sandbox:out/资料", "目录已就绪"),
        (f"复制 sandbox:{h.source} -> sandbox:out/资料/原件.bin", "已复制"),
    ):
        await h.bot.handle_event(_message("/群电脑 " + request))
        receipt, preview = h.sent[-1]
        assert "只整理本人在本群" in preview
        calls = reserve.await_count
        await h.bot.handle_event(_message("/群电脑 确认", receipt=receipt, uid=301))
        h.role = "member"
        await h.bot.handle_event(_message("/群电脑 确认", receipt=receipt))
        assert reserve.await_count == calls
        h.role = "administrator"
        await h.bot.handle_event(_message("/群电脑 确认", receipt=receipt))
        assert label in h.sent[-1][1]
        reserve.assert_awaited_with(-8, -5, actor_is_admin=True)
        await h.bot.handle_event(_message("/群电脑 确认", receipt=receipt))
        assert reserve.await_count == calls + 1

    assert not h.uploads
    assert service.read_file(h.own, {"path": "out/资料/原件.bin"})[0] == h.payload
    assert service.read_file(h.own, {"path": h.source})[0] == h.payload
