"""在 SDK 的 HTTP 边界验证请求、工具续接和按场景切换，不访问真实账号。"""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest
import test_agent_group_dialogue  # noqa: F401
from openai import AsyncOpenAI

from src.plugins.yawn_core import ai_chat, llm, llm_openai
from src.plugins.yawn_core.yawn_agent.group import proactive
from src.plugins.yawn_core.yawn_agent.private import agent as private_agent
from src.plugins.yawn_core.yawn_agent.prompts import (
    capture as prompt_capture,
)
from src.plugins.yawn_core.yawn_agent.prompts import (
    sections as prompt_sections,
)
from src.plugins.yawn_core.yawn_agent.tools import planner as tool_planner

USAGE: dict[str, Any] = {
    "input_tokens": 120,
    "input_tokens_details": {"cached_tokens": 80, "cache_write_tokens": 4},
    "output_tokens": 6,
    "output_tokens_details": {"reasoning_tokens": 1},
    "total_tokens": 126,
}


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> tuple[list[Any], list[Any]]:
    calls, replies = [], []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append((request.url.path, json.loads(request.content)))
        reply = replies.pop(0)
        return (
            reply
            if isinstance(reply, httpx2.Response)
            else httpx2.Response(200, json=reply)
        )

    client = AsyncOpenAI(
        api_key="fixture",
        base_url="https://test.invalid/v1",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)),
    )
    monkeypatch.setattr(llm, "get_client", lambda *_: client)
    monkeypatch.setattr(ai_chat, "_client", client)
    monkeypatch.setattr(
        llm,
        "ai_config",
        llm.AIChatConfig(ai_default_api="responses", ai_model="example"),
    )
    tool_planner.reset_cache_for_tests()
    return calls, replies


def _response(*output: dict[str, Any], status: str = "completed") -> dict[str, Any]:
    return {
        "id": "resp_1",
        "model": "example",
        "object": "response",
        "created_at": 10,
        "status": status,
        "output": list(output),
        "usage": USAGE,
    }


def _text(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


@pytest.mark.asyncio
async def test_actual_responses_roundtrip_and_cache(wire: Any) -> None:
    calls, replies = wire
    call = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_one",
        "name": "read",
        "arguments": "{}",
    }
    reasoning = {
        "type": "reasoning",
        "id": "rs_1",
        "summary": [],
        "encrypted_content": "not-for-trace",
    }
    replies.extend(
        [
            _response(reasoning, call),
            _response(_text("收到")),
            _response(call, status="incomplete"),
        ]
    )
    messages: list[Any] = [
        {"role": "system", "content": "固定前缀"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "图片"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,AA=="},
                },
            ],
        },
    ]
    tools: list[Any] = [
        {
            "type": "function",
            "function": {"name": "read", "parameters": {"type": "object"}},
        }
    ]
    snapshots = []
    llm.add_request_observer(snapshots.append)
    try:
        first = await llm.complete_with_tools_result(
            messages,
            tools,
            tool_choice={"type": "function", "function": {"name": "read"}},
            max_tokens=-1,
        )
        assert first.message and first.message.tool_calls
        assert first.message.tool_calls[0].id == "call_one"
        assert (first.prompt_tokens, first.cached_tokens, first.cache_miss_tokens) == (
            120,
            80,
            40,
        )
        messages.extend(
            [
                private_agent._assistant_with_calls(first.message),
                {"role": "tool", "tool_call_id": "call_one", "content": "result"},
            ]
        )
        second = await llm.complete_with_tools_result(
            messages, tools, tool_choice="none"
        )
        assert second.message and second.message.content == "收到"
        assert "not-for-trace" not in json.dumps(snapshots, default=str)
        assert (await llm.complete_with_tools_result(messages, tools)).message is None
    finally:
        llm.remove_request_observer(snapshots.append)
    path, body = calls[0]
    assert path == "/v1/responses" and body["store"] is False
    assert body["tool_choice"] == {"type": "function", "name": "read"}
    assert body["tools"][0]["strict"] is False and "max_output_tokens" not in body
    assert body["input"][1]["content"][1]["type"] == "input_image"
    snapshot = prompt_capture.build_snapshot(snapshots[1], round_index=2)
    assert snapshot["api"] == "responses"
    assert snapshot["messageStats"][1]["chars"] == len("图片")
    assert snapshot["messageStats"][1]["media"] == 1
    assert snapshot["messageStats"][-1]["chars"] == len("result")
    assert snapshot["toolNames"] == ["read"]
    assert (
        snapshot["response"]["usage"]["cache_write_tokens"]
        == (USAGE["input_tokens_details"]["cache_write_tokens"])
    )
    assert "not-for-trace" not in str(snapshot) and "AA==" not in str(snapshot)
    replay = calls[1][1]
    assert replay["prompt_cache_key"] == body["prompt_cache_key"]
    assert replay["input"][-3:] == [
        reasoning,
        call,
        {"type": "function_call_output", "call_id": "call_one", "output": "result"},
    ]


@pytest.mark.asyncio
async def test_generation_fallback_inherits_protocol(wire: Any) -> None:
    calls, replies = wire
    replies.extend([_response(_text("{}")), _response(_text("{}"))])
    llm.ai_config.agent_memory_reasoning_effort = "low"
    for text in ("one", "two"):
        assert (
            await llm.complete(
                [{"role": "user", "content": text}],
                task="agent_memory",
                response_format={"type": "json_object"},
            )
            == "{}"
        )
    assert calls[0][1]["text"] == {"format": {"type": "json_object"}}
    assert calls[0][1]["reasoning"] == {"effort": "low"}
    assert "extra_body" not in calls[0][1]
    assert calls[0][1]["prompt_cache_key"] == calls[1][1]["prompt_cache_key"]
    llm.ai_config.ai_light_model = "other"
    assert llm.resolve_llm_request("agent_memory").api == "chat"


@pytest.mark.asyncio
async def test_decisions_tool_plan_and_cache_isolation(wire: Any) -> None:
    calls, replies = wire
    llm.ai_config.agent_router_decisions = True
    families = ("web", "history")
    answers = [
        {
            "name": q["name"],
            "type": "predicate",
            "probability": 0.92
            if q["name"] in {"request", "pack_web", "segment_image"}
            else 0.1,
        }
        for q in tool_planner._questions(families)
    ]
    replies.extend(
        [
            {"model": "gpt-6-luna", "answers": answers[::-1], "usage": USAGE},
            _response(_text('{"request":false}')),
            {
                "model": "gpt-6-luna",
                "answers": [{"type": "refusal", "name": "request"}],
                "usage": USAGE,
            },
        ]
    )
    observed = []
    llm.add_request_observer(observed.append)
    try:
        plan = await tool_planner.plan_tools("查今天的天气", families=families)
    finally:
        llm.remove_request_observer(observed.append)
    snapshot = prompt_capture.build_snapshot(observed[0], round_index=1)
    assert snapshot["api"] == "decisions"
    response = snapshot["response"]
    assert response["contentChars"] == len(response["content"])
    assert (
        response["usage"]["cached_tokens"]
        == (USAGE["input_tokens_details"]["cached_tokens"])
    )
    assert response["usage"]["prompt_tokens"] == USAGE["input_tokens"]
    assert plan.request and plan.toolpacks == ("web",) and plan.segments == {"image"}
    assert calls[0][0] == "/v1/decisions"
    payload = calls[0][1]
    questions = {entry["name"]: entry["instructions"] for entry in payload["questions"]}
    assert "联网搜索" in questions["pack_web"]
    assert "发送图片" in questions["segment_image"]
    assert "pack_moderation" not in questions
    assert "toolpacks" not in json.loads(payload["input"][-1]["content"])
    assert (
        await tool_planner.plan_tools("查今天的天气", families=families)
    ).source == "cache"
    llm.ai_config.agent_router_decisions = False
    assert not (
        await tool_planner.plan_tools("查今天的天气", families=families)
    ).request
    assert calls[1][0] == "/v1/responses"
    llm.ai_config.agent_router_decisions = True
    assert not (await tool_planner.plan_tools("改天呢", families=families)).planned


@pytest.mark.asyncio
async def test_named_decisions_preserve_types_and_reject_ambiguous_batches(
    wire: Any,
) -> None:
    calls, replies = wire
    llm.ai_config.agent_router_decisions = True
    request = llm.decision_request("agent_router")
    assert request is not None
    questions = [
        {
            "name": "urgency",
            "type": "score",
            "instructions": "紧急程度",
            "levels": [{"label": level} for level in ("低", "中", "高")],
        },
        {
            "name": "accept",
            "type": "choice",
            "instructions": "是否接受",
            "choices": [{"value": False}, {"value": "false"}],
        },
    ]
    sample = {"confidence": 0.8, "probabilities": []}
    flag = {**sample, "type": "choice", "name": "accept", "choice": False}
    level = {**sample, "type": "score", "name": "urgency", "score": 1.2}
    for answers, expected in (
        ([flag, level], {"accept": False, "urgency": 1.2}),
        ([level, {**flag, "choice": "false"}], {"accept": "false", "urgency": 1.2}),
        ([flag], None),
        ([level, level], None),
        ([level, {**flag, "choice": "other"}], None),
        ([{**level, "score": 2.1}, flag], None),
        ([flag, {"type": "refusal", "name": "urgency"}], None),
    ):
        replies.append({"model": request.model, "usage": USAGE, "answers": answers})
        actual = await llm.decide(
            request, [{"role": "user", "content": "今天要交了"}], questions
        )
        assert actual == expected
        assert calls[-1][0] == "/v1/decisions"
        assert calls[-1][1]["questions"] == questions
    assert not replies


def test_responses_sampling_only_when_reasoning_is_off() -> None:
    params = {
        "messages": [{"role": "user", "content": "你好"}],
        "model": "example",
        "temperature": 0.3,
    }
    assert "temperature" not in llm_openai.response_args("agent_dialogue", params)
    args = llm_openai.response_args(
        "agent_dialogue", {**params, "reasoning_effort": "none"}
    )
    assert args["temperature"] == params["temperature"]
    llm.AIChatConfig(agent_dialogue_reasoning_effort="max")
    args = llm_openai.response_args(
        "agent_dialogue", {**params, "reasoning_effort": "max"}
    )
    assert args["reasoning"] == {"effort": "max"} and "temperature" not in args


@pytest.mark.asyncio
async def test_decisions_only_generate_for_speak(wire: Any) -> None:
    calls, replies = wire
    llm.ai_config.agent_proactive_decisions = True
    for action in ("wait", "close", "speak"):
        answers = [
            {
                "type": "choice",
                "name": "participation",
                "choice": action,
                "confidence": 0.9,
                "probabilities": [],
            }
        ]
        replies.append({"model": "gpt-6-luna", "usage": USAGE, "answers": answers})
    replies.append(_response(_text("你好")))
    override = {"proactive.decisions": {"mode": "disable"}}
    with prompt_sections.use_draft_overrides(override, group_id=-100):
        silent = await proactive._generate_proactive_reply([], group_id=-100)
        assert silent and json.loads(silent)["action"] == "wait" and not calls
    for action in ("wait", "close"):
        draft = {"proactive.decisions": {"mode": "append", "text": "等棋局结束再说。"}}
        with prompt_sections.use_draft_overrides(draft, group_id=-100):
            group = -100 if action == "wait" else 100
            raw = await proactive._generate_proactive_reply(
                [{"role": "user", "content": "聊天"}], group_id=group
            )
        question = calls[-1][1]["questions"][0]
        assert ("等棋局结束再说" in question["instructions"]) is (group < 0)
        assert raw and json.loads(raw)["action"] == action
    assert (
        await proactive._generate_proactive_reply([{"role": "user", "content": "聊天"}])
        == "你好"
    )
    assert [path for path, _ in calls] == ["/v1/decisions"] * 3 + ["/v1/responses"]


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["completed", "incomplete", "failed", None])
async def test_responses_stream_terminal_events(
    wire: Any, terminal: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, replies = wire
    events: list[dict[str, Any]] = [
        {"type": "response.reasoning_summary_text.delta", "delta": "不发送"},
        {"type": "response.output_text.delta", "delta": "收到"},
    ]
    if terminal:
        events.append(
            {
                "type": f"response.{terminal}",
                "response": _response(status=terminal),
            }
        )
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    replies.append(
        httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=body)
    )
    sent, metrics, usage = [], [], []
    monkeypatch.setattr(
        ai_chat, "_record_stream_metric", lambda outcome, _: metrics.append(outcome)
    )
    monkeypatch.setattr(
        ai_chat,
        "_record_ai_usage",
        lambda _, value: usage.append(llm.usage_tokens(value)),
    )

    async def send(text: str) -> None:
        sent.append(text)

    assert (
        await ai_chat.stream_chat_text(send, [{"role": "user", "content": "hello"}])
        == "收到"
    )
    if terminal == "completed":
        assert sent == ["收到"] and metrics == ["success"]
    else:
        assert sent == ["收到", "（生成中断，以上为部分内容）"]
        assert metrics == ["error_partial"]
    if terminal:
        assert (
            usage[0]["cached_tokens"] == USAGE["input_tokens_details"]["cached_tokens"]
        )
    else:
        assert usage == []
    assert calls[0][1]["stream"] and calls[0][1]["store"] is False


@pytest.mark.asyncio
async def test_tool_batches_are_atomic_on_refusal_and_partial_output(wire: Any) -> None:
    _, replies = wire
    call = {
        "type": "function_call",
        "call_id": "call_1",
        "name": "read",
        "arguments": "{}",
    }
    tools: list[Any] = [{"type": "function", "function": {"name": "read"}}]
    refused = {**_text(""), "content": [{"type": "refusal", "refusal": "拒绝"}]}
    replies.extend(
        [
            _response(call, {**call, "call_id": "call_2", "status": "incomplete"}),
            _response(call, call),
            _response(call, refused),
            _response(call, status="failed"),
        ]
    )
    for expected in ("empty", "invalid_tool_calls", "refused", "server"):
        result = await llm.complete_with_tools_result(
            [{"role": "user", "content": "检查状态"}], tools
        )
        assert result.message is None and result.error_kind == expected


def test_wire_cache_key_includes_actual_schema_and_settings() -> None:
    args = {
        "model": "example",
        "messages": [
            {"role": "system", "content": "固定"},
            {"role": "user", "content": "用户输入"},
        ],
    }

    def key(**options: Any) -> str:
        return llm_openai.response_args("agent_dialogue", {**args, **options})[
            "prompt_cache_key"
        ]

    keys = [
        key(),
        key(reasoning_effort="low"),
        key(response_format={"type": "json_object"}),
        key(tools=[{"function": {"name": "read"}}]),
        key(tools=[{"function": {"name": "write"}}]),
    ]
    assert len(set(keys)) == len(keys)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("api", "body", "ok"),
    [
        ("responses", _response(_text("OK")), True),
        ("responses", _response(_text("OK"), status="incomplete"), False),
        (
            "decisions",
            {"answers": [{"type": "predicate", "name": "ok", "probability": 0.9}]},
            True,
        ),
        ("decisions", {"answers": [{"type": "refusal", "name": "ok"}]}, False),
        ("chat", {"choices": [{"message": {"content": "OK"}}]}, True),
        ("chat", {"choices": []}, False),
    ],
)
async def test_model_probe_checks_protocol_result_and_closes_client(
    wire: Any, monkeypatch: pytest.MonkeyPatch, api: Any, body: Any, *, ok: bool
) -> None:
    calls, replies = wire
    client = llm.get_client()
    assert client
    monkeypatch.setattr(llm, "AsyncOpenAI", lambda **_: client)
    replies.append(body)
    probe = llm.test_llm_connection(
        base_url="https://test.invalid/v1", api_key="fixture", model="example", api=api
    )
    if ok:
        assert await probe >= 0
    else:
        with pytest.raises(ValueError, match="没有收到有效结果"):
            await probe
    assert len(calls) == 1 and client.is_closed()
