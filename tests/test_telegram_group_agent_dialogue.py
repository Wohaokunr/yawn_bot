"""Drive registered native group text through the original Agent model loop."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

import pytest
from nonebot import message as nb_message
from nonebot.adapters.telegram.event import Event
from nonebot.adapters.telegram.model import Message
from nonebot.drivers import Request, Response
from openai.types.chat import ChatCompletionMessage
from test_telegram_group_capture import capture_db
from test_telegram_group_transport import GROUP_ID, _bot, _group_update
from test_telegram_private_transport import core, request_adapter

__all__ = ["capture_db", "core"]


@pytest.mark.asyncio
async def test_registered_group_mentions_replies_wake_and_current_admission(  # noqa: PLR0915
    capture_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.plugins.yawn_core.llm import LLMToolCompletionResult
    from src.plugins.yawn_core.yawn_agent import dialogue, telegram_group_dialogue

    _, db, models, _ = capture_db
    adapter, bot = _bot()
    monkeypatch.setattr(bot.adapter, "_capture_target", (bot.self_id, GROUP_ID))
    monkeypatch.setattr(bot.adapter, "_startup_check_groups", (GROUP_ID,))
    monkeypatch.setattr(
        bot.adapter, "startup_self_check", lambda _sid: ("disabled", "admin")
    )
    monkeypatch.setattr(nb_message, "_event_preprocessors", set())
    monkeypatch.setattr(nb_message, "_run_preprocessors", set())

    @asynccontextmanager
    async def session() -> Any:
        yield db

    monkeypatch.setattr(telegram_group_dialogue, "get_session", session)
    observed: list[str] = []
    sent: list[str] = []

    async def complete(
        messages: Any, tools: Any, **kwargs: Any
    ) -> LLMToolCompletionResult:
        assert tools == [] and kwargs["task"] == "agent_dialogue"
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
