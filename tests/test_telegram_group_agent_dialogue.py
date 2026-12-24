"""Drive registered native group text through the original Agent model loop."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.adapters.telegram.model import Message
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import GROUP_ID, _bot, _group_update
from test_telegram_private_transport import core, request_adapter

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
@pytest.mark.parametrize("deepseek_enabled", [False, True])
async def test_registered_group_mentions_replies_wake_and_current_admission(  # noqa: PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, *, deepseek_enabled: bool
) -> None:
    from src.plugins.yawn_core import deepseek
    from src.plugins.yawn_core.llm import LLMToolCompletionResult, resolve_llm_request
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.group import dialogue

    _, db, models, _ = capture_db
    adapter, bot = _bot()
    monkeypatch.setattr(deepseek, "api_key", lambda: "synthetic-key")
    monkeypatch.setattr(deepseek.config, "deepseek_telegram_group", deepseek_enabled)
    monkeypatch.setattr(deepseek.config, "deepseek_qq_group", True)
    expected_model = (
        deepseek.MODEL
        if deepseek_enabled
        else resolve_llm_request("agent_dialogue").model
    )
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    observed: list[str] = []
    sent: list[str] = []

    async def complete(
        messages: Any, tools: Any, **kwargs: Any
    ) -> LLMToolCompletionResult:
        assert tools == [] and kwargs["task"] == "agent_dialogue"
        assert deepseek.in_dialogue_turn("telegram") is deepseek_enabled
        assert not deepseek.in_qq_turn()
        assert resolve_llm_request("agent_dialogue").model == expected_model
        assert "禁止复用的 QQ 内容" not in str(messages)
        assert any(m["role"] == "system" for m in messages)
        observed.append(messages[-1]["content"])
        if "处理中撤权" in observed[-1]:
            monkeypatch.setattr(bot.adapter, "_capture_membership_changed", True)
        message = ChatCompletionMessage(role="assistant", content="群聊已回复")
        if "禁止调用工具" in observed[-1]:
            message = ChatCompletionMessage.model_validate(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "unsolicited",
                            "type": "function",
                            "function": {"name": "send_message", "arguments": "{}"},
                        }
                    ],
                }
            )
        return LLMToolCompletionResult(
            message,
            "stop",
            None,
            None,
            None,
            None,
            "ok",
            0,
        )

    async def request(setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        payload = setup.json
        assert payload is not None and payload["chat_id"] == str(GROUP_ID)
        sent.append(payload["text"])
        raw = _group_update("群聊已回复")["message"]
        raw["message_id"] = 100 + len(sent)
        possible_message = Message.model_validate(raw).model_dump(
            by_alias=True, mode="json", exclude_none=True
        )
        return Response(
            200, content=json.dumps({"ok": True, "result": possible_message})
        )

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)
    monkeypatch.setattr(adapter, "request", request_adapter(request))

    async def dispatch(text: str, **fields: Any) -> None:
        raw = _group_update(text)
        raw["message"].update(fields)
        await bot.handle_event(Event.parse_event(raw))

    await dispatch("小助手，没开关")
    assert not observed and not sent
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")

    mention = {"type": "mention", "offset": 0, "length": 8}
    await dispatch("普通群聊")
    await dispatch("/测试 小助手 这条命令不交给群 Agent")
    await dispatch("@ElseBot 别叫错", entities=[mention])
    await dispatch("转发里带小助手", forward_sender_name="synthetic")
    assert not observed and not sent

    await dispatch("@YawnBot 帮我回复", entities=[mention])
    quote = _group_update("禁止复用的 QQ 内容")["message"]
    quote.update(from_={"id": int(bot.self_id), "is_bot": True, "first_name": "Bot"})
    quote["from"] = quote.pop("from_")
    await dispatch("这是回复入口", reply_to_message=quote)
    await dispatch("小助手，唤醒入口")
    assert len(observed) == len(sent) == 3  # noqa: PLR2004
    assert "这是回复入口" in observed[1]

    config = await db.get(models["GroupAgentConfig"], -8)
    assert config is not None
    config.explicit_wakeup_enabled = False
    await db.commit()
    await dispatch("小助手，此时唤醒已关闭")
    assert len(sent) == len(observed)

    feature = await db.get(models["GroupFeature"], (-8, "group_agent"))
    assert feature is not None
    feature.enabled = False
    await db.commit()
    await dispatch("@YawnBot 管理员关闭 Agent", entities=[mention])
    assert len(sent) == len(observed)
    feature.enabled = True
    await db.commit()

    await dispatch("@YawnBot 禁止调用工具", entities=[mention])
    assert sent[-1] == dialogue._TURN_END_NOTICE
    assert len(sent) == len(observed)

    await dispatch("@YawnBot 处理中撤权", entities=[mention])
    assert len(observed) == len(sent) + 1
    await dispatch("@YawnBot 撤权后不能触发", entities=[mention])
    assert len(observed) == len(sent) + 1


@pytest.mark.asyncio
async def test_registered_text_history_only_uses_current_telegram_group_and_bot(  # noqa: PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from sqlalchemy import select

    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import now_beijing
    from src.plugins.yawn_core.yawn_agent.group import dialogue

    capture, db, models, _ = capture_db
    adapter, bot = _bot()
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.delenv("TELEGRAM_GROUP_AGENT_CONTEXT", raising=False)

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    requests: list[str] = []
    reply_group = GROUP_ID

    async def complete(messages: Any, **_kwargs: Any) -> LLMToolCompletionResult:
        requests.append(json.dumps(messages, ensure_ascii=False))
        return LLMToolCompletionResult(
            ChatCompletionMessage(role="assistant", content="确认是蓝色钥匙"),
            "stop",
            None,
            None,
            None,
            None,
            "ok",
            0,
        )

    async def complete_group(
        messages: Any, _tools: Any, **kwargs: Any
    ) -> LLMToolCompletionResult:
        return await complete(messages, **kwargs)

    async def request(setup: Request) -> Response:
        assert setup.url.path.endswith("/sendMessage")
        payload = setup.json
        assert payload is not None and payload["chat_id"] == str(GROUP_ID)
        message = _group_update("确认是蓝色钥匙")["message"]
        message["message_id"] = 40 + len(requests)
        message["chat"]["id"] = reply_group
        return Response(200, content=json.dumps({"ok": True, "result": message}))

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete_group)
    monkeypatch.setattr(adapter, "request", request_adapter(request))

    history = _group_update("蓝色钥匙放在纸盒里")
    history["message"]["message_id"] = 5
    assert await capture(history) == "stored"

    Msg = models["GroupAgentMessage"]  # noqa: N806 - mapped model
    now = now_beijing()
    existing = {
        "bot_id": -4,
        "group_id": -8,
        "user_id": -5,
        "received_at": now,
        "expires_at": now + timedelta(days=1),
    }
    db.add_all(
        [
            Msg(**{**existing, **override}, message_id=message_id, normalized_text=text)
            for message_id, text, override in (
                (6, "hidden-optout", {"user_id": -3}),
                (7, "hidden-other-bot", {"bot_id": -9}),
                (8, "hidden-other-group", {"group_id": GROUP_ID}),
                (9, "hidden-forward", {"forward_tree": [{"user_id": -5}]}),
                (10, "hidden-attachment", {"media_refs": [{"file_id": "hidden-file"}]}),
                (11, "hidden-expired", {"expires_at": now - timedelta(seconds=1)}),
                (12, "hidden-qq-author", {"user_id": 1234}),
                (13, "hidden-former-member", {"user_id": -6}),
                (14, "hidden-disabled-member", {"user_id": -7}),
                (30, "hidden-future", {}),
            )
        ]
    )
    db.add_all(
        [
            models["AgentPrivacy"](group_id=-8, user_id=-3, opted_out=True),
            models["BotUser"](user_id=-6, platform="telegram", platform_id="306"),
            models["BotUser"](user_id=-7, platform="telegram", platform_id="307"),
            models["UserGroup"](group_id=-8, user_id=-6, is_active=False),
            models["UserGroup"](group_id=-8, user_id=-7),
            models["UserFeature"](
                group_id=-8, user_id=-7, feature="group_agent", enabled=False
            ),
        ]
    )
    await db.commit()

    async def dispatch(message_id: int) -> None:
        raw = _group_update("小助手，蓝色钥匙放哪？")
        raw["message"]["message_id"] = message_id
        await bot.handle_event(Event.parse_event(raw))

    await dispatch(19)
    assert "蓝色钥匙放在纸盒里" not in requests[-1]
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_CONTEXT", "1")
    reply_group = GROUP_ID - 1
    await dispatch(20)
    assert "蓝色钥匙放在纸盒里" in requests[-1]
    assert "hidden-" not in requests[-1]
    assert not (await db.scalars(select(Msg).where(Msg.role == "bot"))).all()
    reply_group = GROUP_ID
    await dispatch(21)
    (row,) = (await db.scalars(select(Msg).where(Msg.role == "bot"))).all()
    assert (row.bot_id, row.group_id, row.normalized_text) == (-4, -8, "确认是蓝色钥匙")
    # Past the confirmed receipt, the same bot reply enters its own group history.
    await dispatch(50)
    assert "确认是蓝色钥匙" in requests[-1]


@pytest.mark.asyncio
async def test_original_group_caption_reaches_shared_inbox_tool(  # noqa: PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from test_telegram_group_media_computer_ports import _health
    from test_telegram_private_shared_todo import _call, _proposal

    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.telegram_group import (
        require_explicit_telegram_group_route,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        inbox as telegram_group_inbox,
    )
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        media_computer_ports as media,
    )
    from src.plugins.yawn_core.yawn_agent.group import dialogue
    from src.yawn_telegram_media_update import parse_media_update

    _, db, _, _ = capture_db
    _, bot = _bot()
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _: ("disabled", "admin")
    )
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    guarded = {
        proc
        for proc in nb_message._run_preprocessors
        if proc.call is require_explicit_telegram_group_route
    }
    assert guarded
    monkeypatch.setattr(nb_message, "_run_preprocessors", guarded)
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv(media.SANDBOX, "1")

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    settings = media.sandbox_policy.SandboxSettings(
        enabled=True, admin_only=False, inbox_enabled=True, allowed_groups=[-8]
    )
    monkeypatch.setattr(media.sandbox_policy, "load_settings", lambda: settings)
    monkeypatch.setattr(media.sandbox_policy, "inbox_usage", lambda _: {"bytes": 0})
    monkeypatch.setattr(media.sandbox_policy, "record_inbox_usage", lambda *_, **__: {})
    runner = AsyncMock()
    runner.endpoint.transport_label = "unix"
    health = _health()
    health["features"].append("upload_guard")
    runner.health.return_value = health
    runner.list_files.return_value = {"items": []}
    runner.write_file.return_value = {"file": {"path": "inbox/notes.txt", "size": 4}}
    monkeypatch.setattr(media, "SandboxClient", lambda: runner)
    monkeypatch.setattr(telegram_group_inbox, "SandboxClient", lambda: runner)
    download = AsyncMock(return_value=b"data")
    monkeypatch.setattr(
        telegram_group_inbox,
        "TelegramFileDownload",
        lambda _: SimpleNamespace(download=download),
    )
    send = AsyncMock(return_value=None)
    monkeypatch.setattr(bot.adapter, "send_guarded_group_agent_text", send)
    result = []

    async def complete(messages: Any, tools: Any, **_kwargs: Any) -> Any:
        # A raw file ID or bytes must not be included in the model context.
        assert "native_document_001" not in str(messages)
        previous = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if previous:
            result.extend(previous)
            reply = ChatCompletionMessage(role="assistant", content="已入箱")
        else:
            names = {tool["function"]["name"] for tool in tools}
            assert {"import_attachments", "list_chat_attachments"} <= names
            assert not names.intersection(
                {"run_shell", "run_python", "import_group_file"}
            )
            reply = _proposal(_call("import-original", "import_attachments", {}))
        return LLMToolCompletionResult(reply, "stop", None, None, None, None, "ok", 0)

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)

    async def dispatch(caption: str, **fields: Any) -> None:
        raw = _group_update(caption)
        raw["message"].pop("text")
        raw["message"].update(
            caption=caption,
            document={
                "file_id": "native_document_001",
                "file_unique_id": "synthetic_document",
                "file_size": 4,
                "file_name": "notes.txt",
                "mime_type": "text/plain",
            },
            **fields,
        )
        await bot.handle_event(parse_media_update(raw))

    await dispatch("文件入箱")
    await dispatch("小助手，文件入箱", has_protected_content=True)
    download.assert_not_awaited()
    await dispatch("小助手，文件入箱")
    download.assert_awaited_once_with(
        "native_document_001", file_name="notes.txt", size_bytes=4
    )
    runner.write_file.assert_awaited_once()
    assert "sandbox:inbox/notes.txt" in str(result)
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["delivered", "revoked", "disabled", "wrong_group", "ungrounded"],
)
async def test_scheduled_native_group_text_uses_existing_wake_prompt(
    capture_db: Any, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    from datetime import datetime, timezone

    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group.capabilities import (
        TELEGRAM_TEXT,
    )
    from src.plugins.yawn_core.yawn_agent.context.models import CurrentTurn
    from src.plugins.yawn_core.yawn_agent.group import dialogue
    from src.plugins.yawn_core.yawn_agent.group.native_text import (
        process_native_group_text,
        run_native_scheduled_group_text,
    )
    from src.plugins.yawn_core.yawn_agent.schedule.wake import (
        WAKE_TRIGGER_SOURCE,
        ScheduledWake,
        current_wake,
    )

    _, db, models, _ = capture_db
    config = await db.get(models["GroupAgentConfig"], -8)
    assert config is not None
    config.enabled = mode != "disabled"
    creator = 711
    wake = ScheduledWake(
        group_id=config.group_id if mode != "wrong_group" else -9,
        task_id=173, title="每周读书提示", creator_user_id=creator, creator_name="小猫",
        planned_at=datetime(2026, 12, 10, 18, tzinfo=timezone.utc),
        run_number=2, max_runs=6,
        schedule="每周四 18:00", created_at=None, previous_output="读第 3 章",
        mention_creator=True, mention_user_ids=(712,), mention_all_announced=True,
    )
    observed: list[str] = []
    sent: list[str] = []
    admitted = True

    async def complete(messages: Any, tools: Any, **_kwargs: Any) -> Any:
        nonlocal admitted
        assert tools == []
        assert current_wake() is not None
        payload = str(messages)
        assert "本轮不是有人刚发消息" in payload
        assert "scheduled_wake" in payload
        assert "每周读书提示" in payload and "读第 3 章" not in payload
        assert '"remind_members":' not in payload
        assert '"mention_all_sent":' not in payload
        assert "到点给本群读书提示" in payload
        observed.append(payload)
        if mode == "revoked":
            admitted = False
        return LLMToolCompletionResult(
            ChatCompletionMessage(role="assistant", content="本次读第 4 章"),
            "stop", None, None, None, None, "ok", 0,
        )

    async def allowed() -> bool:
        return admitted

    async def send(body: str) -> None:
        sent.append(body)

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)
    if mode == "ungrounded":
        await process_native_group_text(
            config,
            CurrentTurn(
                None, creator, "小猫", "member", None,
                "到点给本群读书提示", trigger=WAKE_TRIGGER_SOURCE,
            ),
            platform=TELEGRAM_TEXT, bot_id=31, allowed=allowed, send=send,
        )
    else:
        await run_native_scheduled_group_text(
            config,
            wake,
            "到点给本群读书提示",
            platform=TELEGRAM_TEXT,
            bot_id=31,
            allowed=allowed,
            send=send,
        )
    assert bool(observed) == (mode in {"delivered", "revoked"})
    assert sent == (["本次读第 4 章"] if mode == "delivered" else [])
    assert current_wake() is None
