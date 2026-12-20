"""OpenAI 协议边界。应用只保留一种回合格式，Responses 无状态续接。"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from openai.types.chat import ChatCompletion, ChatCompletionMessage
from pydantic import PrivateAttr

if TYPE_CHECKING:
    from collections.abc import Sequence

    from openai.types.responses import Response


class _ResponseMessage(ChatCompletionMessage):
    _output: list[dict[str, Any]] = PrivateAttr(default_factory=list)


class _AssistantTurn(dict[str, Any]):
    """回放项不属于消息字段，不能进聊天存储、Trace 或另一种协议。"""

    output: list[dict[str, Any]]


def assistant_turn(message: object, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(message, _ResponseMessage):
        return payload
    turn = _AssistantTurn(payload)
    turn.output = message._output
    return turn


def _part(part: dict[str, Any]) -> dict[str, Any]:
    kind = part["type"]
    if kind == "text":
        return {"type": "input_text", "text": part["text"]}
    if kind == "image_url":
        image = part["image_url"]
        return {
            "type": "input_image",
            "image_url": image["url"],
            "detail": image.get("detail", "auto"),
        }
    if kind == "file":
        return {**part.get("file", part), "type": "input_file"}
    return part


def input_items(messages: Sequence[Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, _AssistantTurn):
            items.extend(msg.output)
            continue
        role, content = msg["role"], msg.get("content")
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": msg["tool_call_id"],
                    "output": content or "",
                }
            )
            continue
        if content:
            items.append(
                {
                    "role": role,
                    "content": [_part(p) for p in content]
                    if isinstance(content, list)
                    else content,
                }
            )
        items.extend(
            {
                "type": "function_call",
                "call_id": call["id"],
                "name": call["function"]["name"],
                "arguments": call["function"]["arguments"],
            }
            for call in msg.get("tool_calls") or ()
        )
    return items


def prefix_key(
    task: str, model: str, messages: Sequence[Any], *, settings: dict[str, Any]
) -> str:
    """按实际工具、推理档和输出约束路由，不含用户输入、媒体或工具结果。"""

    head = (
        messages[0]
        if messages and messages[0].get("role") in {"system", "developer"}
        else None
    )
    prefix = {
        key: settings[key] for key in ("tools", "text", "reasoning", "questions")
        if key in settings
    }
    raw = json.dumps(
        [task, model, head, prefix], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def response_args(task: str, params: dict[str, Any]) -> dict[str, Any]:
    """将 Chat 消息、工具、输出约束转换成 Responses 的公开字段。"""

    model, messages = params["model"], params["messages"]
    args: dict[str, Any] = {
        "model": model,
        "input": input_items(messages),
        "store": False,
        "stream": params.get("stream", False),
    }
    if "max_tokens" in params:
        args["max_output_tokens"] = max(16, params["max_tokens"])
    if "reasoning_effort" in params:
        args["reasoning"] = {"effort": params["reasoning_effort"]}
    # 未显式关闭推理的模型可能默认开启推理并拒绝采样参数。
    if "temperature" in params and params.get("reasoning_effort") == "none":
        args["temperature"] = params["temperature"]
    if fmt := params.get("response_format"):
        args["text"] = {
            "format": (
                {"type": "json_schema", **fmt["json_schema"]}
                if fmt["type"] == "json_schema"
                else fmt
            )
        }
    if tools := params.get("tools"):
        args["tools"] = [
            {"type": "function", "strict": False, **tool["function"]} for tool in tools
        ]
        args["include"] = ["reasoning.encrypted_content"]
        if choice := params.get("tool_choice"):
            args["tool_choice"] = (
                {"type": "function", "name": choice["function"]["name"]}
                if isinstance(choice, dict)
                else choice
            )
    args["prompt_cache_key"] = prefix_key(task, model, messages, settings=args)
    return args


def response_completion(response: Response) -> ChatCompletion:
    """一次性转换输出。截断、拒答和失败都不能执行半截的工具调用。"""

    calls = []
    texts = []
    refused = False
    partial = response.status == "incomplete" or response.incomplete_details is not None
    for item in response.output:
        if getattr(item, "status", None) in {"in_progress", "incomplete"}:
            partial = True
        if item.type == "function_call":
            calls.append(
                {
                    "type": "function",
                    "id": item.call_id,
                    "function": {"name": item.name, "arguments": item.arguments},
                }
            )
        elif item.type == "message":
            for part in item.content:
                if part.type == "output_text":
                    texts.append(part.text)
                elif part.type == "refusal":
                    refused = True
    finish = "tool_calls" if calls else "stop"
    if partial or refused or response.status not in {None, "completed"}:
        why = getattr(response.incomplete_details, "reason", None)
        truncated = partial and why != "content_filter" and not refused
        finish = "length" if truncated else "content_filter"
        calls.clear()
        texts.clear()
    message = _ResponseMessage.model_validate(
        {
            "role": "assistant",
            "content": "".join(texts) or None,
            "tool_calls": calls or None,
        }
    )
    if calls:
        message._output = [
            i.model_dump(mode="json", exclude_none=True) for i in response.output
        ]
    usage = response.usage
    return ChatCompletion.model_validate(
        {
            "id": response.id,
            "model": response.model,
            "object": "chat.completion",
            "created": int(response.created_at),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {
                "prompt_tokens": usage.input_tokens,
                "completion_tokens": usage.output_tokens,
                "total_tokens": usage.total_tokens,
                "prompt_tokens_details": usage.input_tokens_details.model_dump()
                if usage.input_tokens_details
                else None,
                "completion_tokens_details": usage.output_tokens_details.model_dump()
                if usage.output_tokens_details
                else None,
            }
            if usage
            else None,
        }
    )
