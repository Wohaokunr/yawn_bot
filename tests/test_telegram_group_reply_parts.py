"""Registered group Agent: isolated user-requested text segments, replies and pacing."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import (
    GROUP_ID,
    _bot,
    _get_member_payload,
    _group_update,
)
from test_telegram_private_shared_todo import _call, _proposal
from test_telegram_private_transport import TELEGRAM_ID, core, request_adapter

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "confirmed",
        "unknown",
        "revoked",
        "forged",
        "mixed",
        "wrong_owner",
        "wrong_ref",
        "url",
        "mention_mismatch",
        "photo_mismatch",
        "dice",
    ],
)
async def test_requested_send_message_through_verified_group_adapter(  # noqa: C901, PLR0915
    capture_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent.adapters.telegram.group import (
        dialogue as telegram_group_dialogue,
    )
    from src.plugins.yawn_core.yawn_agent.group import dialogue
    from src.yawn_telegram_media_update import parse_media_update

    mixed = case not in {"confirmed", "unknown", "revoked", "forged"}
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_MEDIA_REPLY", "1")
    _, db, _, _ = capture_db
    adapter, bot = _bot()
    monkeypatch.setenv("TELEGRAM_GROUP_AGENT_DIALOGUE", "1")
    monkeypatch.setenv("AGENT_REPLY_PACE", "0")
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
    sent: list[str] = []
    errors: list[Any] = []
    rounds = 0
    event_id = 201

    async def complete(
        messages: Any, tools: Any, **_kw: Any
    ) -> LLMToolCompletionResult:
        nonlocal rounds
        rounds += 1
        if previous := [m for m in messages if m["role"] == "tool"]:
            errors.append(json.loads(previous[-1]["content"]))
            response = ChatCompletionMessage(role="assistant", content="拒绝")
        else:
            assert [tool["function"]["name"] for tool in tools] == ["send_message"]
            args: dict[str, object] = {
                "segments": [
                    {"type": "reply", "message_id": event_id + (case == "forged")},
                    {"type": "text", "text": "第一句"},
                    {"type": "text", "text": "第二句"},
                ],
                "rhythm": "split",
            }
            if mixed:
                args["segments"] = [
                    {"type": "at", "user_id": TELEGRAM_ID + (case == "wrong_owner")},
                    {"type": "text", "text": "第一句"},
                    {"type": "dice"}
                    if case == "dice"
                    else {
                        "type": "image",
                        "file": "https://invalid.example/image"
                        if case == "url"
                        else "reply:original",
                    },
                ]
            response = _proposal(_call("first", "send_message", args))
        return LLMToolCompletionResult(
            response, "stop", None, None, None, None, "ok", 0
        )

    async def request(setup: Request) -> Response:
        method = setup.url.path.rsplit("/", 1)[-1]
        body = setup.json or {}
        assert int(body["chat_id"]) == GROUP_ID
        if method == "getChatMember":
            assert int(body["user_id"]) == TELEGRAM_ID
            result = _get_member_payload(
                "left" if sent and case == "revoked" else "member", TELEGRAM_ID
            )
        elif method in {"sendPhoto", "sendDice"}:
            assert sent == ["你 第一句"]
            sent.append(method)
            result = _group_update("原图")["message"]
            result.pop("text")
            result["message_id"] = 302
            result["from"] = {
                "id": int(bot.self_id),
                "is_bot": True,
                "first_name": "Bot",
            }
            if method == "sendPhoto":
                assert body["photo"] == "my-original"
                result["photo"] = [
                    {
                        "file_id": "new-id",
                        "file_unique_id": (
                            "incorrect" if case == "photo_mismatch" else "my-unique"
                        ),
                        "width": 16,
                        "height": 16,
                    }
                ]
            else:
                assert body["emoji"] == "🎲"
                result["dice"] = {"emoji": "🎲", "value": 3}
        else:
            assert method == "sendMessage"
            sent.append(body["text"])
            result = _group_update(body["text"])["message"]
            result["message_id"] = 300 + len(sent)
            result["from"] = {
                "id": int(bot.self_id),
                "is_bot": True,
                "first_name": "Bot",
            }
            if mixed and body["text"] != "拒绝":
                entities = json.loads(body["entities"])
                assert entities[0]["user"]["id"] == TELEGRAM_ID
                assert entities[0]["type"] == "text_mention"
                if case == "mention_mismatch":
                    entities[0]["user"]["id"] += 1
                result["entities"] = entities
            elif not mixed and len(sent) == 1 and case != "forged":
                params = json.loads(body["reply_parameters"])
                assert params["message_id"] == event_id
                quoted = _group_update("本群分条回复")["message"]
                quoted["message_id"] = event_id + (case == "unknown")
                result["reply_to_message"] = quoted
            else:
                assert "reply_parameters" not in body
        return Response(200, content=json.dumps({"ok": True, "result": result}))

    monkeypatch.setattr(dialogue, "complete_with_tools_result", complete)
    monkeypatch.setattr(adapter, "request", request_adapter(request))
    raw = _group_update("小助手，本群分条回复：第一句|||第二句")
    raw["message"]["message_id"] = event_id
    if mixed:
        raw["message"]["text"] = "小助手，本群分条回复：[提及我]第一句" + (
            "[骰子]" if case == "dice" else "[原图]"
        )
        if case != "dice":
            referenced = _group_update("本人原图")["message"]
            referenced.pop("text")
            referenced["message_id"] = event_id - 1
            if case == "wrong_ref":
                referenced["from"]["id"] += 1
            referenced["photo"] = [
                {
                    "file_id": "my-original",
                    "file_unique_id": "my-unique",
                    "width": 16,
                    "height": 16,
                    "file_size": 512,
                }
            ]
            raw["message"]["reply_to_message"] = referenced
        await bot.handle_event(parse_media_update(raw))
    else:
        await bot.handle_event(Event.parse_event(raw))
    if case == "wrong_ref":
        assert not sent and rounds == 0
    elif case in {"forged", "wrong_owner", "url"}:
        assert errors and not errors[0]["ok"]
        assert sent == ["拒绝"]
    elif mixed:
        assert rounds == 1 and not errors, (sent, errors)
        assert sent == (
            ["你 第一句"]
            if case == "mention_mismatch"
            else ["你 第一句", "sendDice" if case == "dice" else "sendPhoto"]
        )
    else:
        assert rounds == 1 and not errors, (sent, errors)
        assert sent == (["第一句", "第二句"] if case == "confirmed" else ["第一句"])
