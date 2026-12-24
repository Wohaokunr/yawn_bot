# ruff: noqa: E501,PLR0913,PLR2004,TRY003
"""共享 LLM 客户端：OpenAI 兼容端点的配置、路由与非流式补全。

ai_chat 的流式对话与各 AI 子插件共用同一客户端、三级模型档位与
任务路由配置。非流式 complete()
面向"一次调用拿完整结果"的场景（如狼人杀 AI 决策），带总超时
与并发上限：失败一律返回 None，由调用方决定降级策略。
complete_with_tools() 面向 agentic 场景（如跑团 KP 经 tool_call
驱动系统判定），返回完整 message 供调用方续接工具循环。
"""

import asyncio
import hashlib
import re
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, Optional
from urllib.parse import urlparse

from nonebot import get_plugin_config, logger
from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    DefaultAsyncHttpxClient,
    OpenAIError,
)
from openai.types.chat import (
    ChatCompletionMessage,
    ChatCompletionMessageParam,
    ChatCompletionToolParam,
)
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

from . import llm_openai

GenerationAPI = Literal["chat", "responses"]
DecisionTask = Literal["agent_router", "agent_proactive"]
LLMProfile = Literal["default", "light", "vision"]
ThinkingMode = Literal["auto", "enabled", "disabled"]
TaskThinkingMode = Literal["inherit", "auto", "enabled", "disabled"]
MultimodalMode = Literal["auto", "supported", "unsupported"]
# auto 交由模型决定。协议层负责转换推理字段。
ReasoningEffort = Literal["auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"]
TaskReasoningEffort = Literal["inherit", ReasoningEffort]
# 传给 max_tokens 表示“不限制输出长度”：请求里不带 max_tokens，交给推理等级控制。
NO_OUTPUT_LIMIT = -1
LLMTask = Literal[
    "core_chat",
    "agent_dialogue",
    "agent_proactive",
    "agent_memory",
    "agent_image",
    "agent_router",
    "rpg_kp",
    "rpg_npc_router",
    "rpg_npc",
    "ww_decision",
    "ww_speech",
]

_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_MAX_CUSTOM_PROVIDERS = 16


class LLMProviderConfig(BaseModel):
    """一个命名 OpenAI-compatible 提供商的非敏感配置。"""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    base_url: str

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url 必须是绝对 HTTP/HTTPS 地址")
        return normalized


class LLMRoutingConfig(BaseModel):
    """共享模型档位、能力以及各子插件任务的路由配置。"""

    ai_light_model: Optional[str] = None
    ai_vision_model: Optional[str] = None
    ai_providers: list[LLMProviderConfig] = Field(default_factory=list)
    ai_proxy_providers: set[str] = Field(default_factory=set)
    ai_proxy_url: SecretStr | None = Field(default=None, repr=False)
    ai_provider_api_keys: dict[str, SecretStr] = Field(
        default_factory=dict, repr=False
    )
    ai_default_provider: str = "default"
    ai_light_provider: str = "default"
    ai_vision_provider: str = "default"
    ai_default_api: GenerationAPI = "chat"
    ai_light_api: GenerationAPI = "chat"
    ai_vision_api: GenerationAPI = "chat"
    ai_decision_provider: str = "default"
    ai_decision_model: str = Field(default="gpt-6-luna", min_length=1)
    agent_router_decisions: bool = False
    agent_proactive_decisions: bool = False
    ai_default_thinking: ThinkingMode = "auto"
    ai_light_thinking: ThinkingMode = "disabled"
    ai_vision_thinking: ThinkingMode = "disabled"
    ai_default_reasoning_effort: ReasoningEffort = "auto"
    ai_light_reasoning_effort: ReasoningEffort = "auto"
    ai_vision_reasoning_effort: ReasoningEffort = "auto"
    ai_default_multimodal: MultimodalMode = "auto"
    ai_light_multimodal: MultimodalMode = "auto"

    agent_dialogue_llm_profile: LLMProfile = "default"
    agent_dialogue_thinking: TaskThinkingMode = "inherit"
    agent_dialogue_reasoning_effort: TaskReasoningEffort = "inherit"
    agent_proactive_llm_profile: LLMProfile = "light"
    agent_proactive_thinking: TaskThinkingMode = "inherit"
    agent_proactive_reasoning_effort: TaskReasoningEffort = "inherit"
    agent_memory_llm_profile: LLMProfile = "light"
    agent_memory_thinking: TaskThinkingMode = "inherit"
    agent_memory_reasoning_effort: TaskReasoningEffort = "inherit"
    agent_image_llm_profile: LLMProfile = "vision"
    agent_image_thinking: TaskThinkingMode = "inherit"
    agent_image_reasoning_effort: TaskReasoningEffort = "inherit"
    # 工具路由：只看当前这条消息、不带群上下文，决定本轮预先开放哪些工具包。
    agent_router_enabled: bool = True
    agent_router_llm_profile: LLMProfile = "light"
    agent_router_thinking: TaskThinkingMode = "inherit"
    agent_router_reasoning_effort: TaskReasoningEffort = "inherit"

    rpg_kp_llm_profile: LLMProfile = "default"
    rpg_kp_thinking: TaskThinkingMode = "inherit"
    rpg_npc_router_llm_profile: LLMProfile = "light"
    rpg_npc_router_thinking: TaskThinkingMode = "inherit"
    rpg_npc_llm_profile: LLMProfile = "light"
    rpg_npc_thinking: TaskThinkingMode = "inherit"

    ww_decision_llm_profile: LLMProfile = "default"
    ww_decision_thinking: TaskThinkingMode = "inherit"
    ww_speech_llm_profile: LLMProfile = "light"
    ww_speech_thinking: TaskThinkingMode = "inherit"

    agent_media_cache_ttl: int = 86400
    agent_media_cache_dir: str = "data/agent_media"
    agent_remote_media_enabled: bool = True
    agent_remote_media_ttl_days: int = 7
    agent_remote_media_max_bytes: int = 64 * 1024 * 1024
    agent_remote_media_provider: str = "auto"
    # NapCat/QQNT received-image segments expose signed image URLs on these
    # QQ-owned CDN hosts.  This remains an exact allowlist: explicitly setting
    # AGENT_MEDIA_ALLOWED_HOSTS= still disables remote image downloads.
    # ``*.qpic.cn`` 这种写法匹配子域名（c2cpicdw.qpic.cn 等）。
    agent_media_allowed_hosts: str = "gchat.qpic.cn,multimedia.nt.qq.com.cn,*.qpic.cn"
    # QQ 图床偶发 HTTPS 握手失败时，改用 http 对同一白名单地址再试一次。
    agent_media_http_fallback: bool = True
    # 取不到图片字节时，是否把白名单链接直接交给模型服务商去下载。
    agent_media_url_passthrough: bool = True
    # 群里有新图片时提前转述并记进历史：off / triggered（只转述 Bot 被叫时看过的图）/ all。
    agent_image_auto_caption: Literal["off", "triggered", "all"] = "triggered"

    @model_validator(mode="after")
    def validate_providers(self) -> "LLMRoutingConfig":
        if len(self.ai_providers) > _MAX_CUSTOM_PROVIDERS:
            raise ValueError(f"AI_PROVIDERS 最多 {_MAX_CUSTOM_PROVIDERS} 个")
        provider_ids = [item.id for item in self.ai_providers]
        if "default" in provider_ids:
            raise ValueError("default 是内置提供商 ID，不能在 AI_PROVIDERS 中重复定义")
        if len(provider_ids) != len(set(provider_ids)):
            raise ValueError("AI_PROVIDERS 中的提供商 ID 必须唯一")
        unknown_keys = set(self.ai_provider_api_keys) - set(provider_ids)
        if unknown_keys:
            raise ValueError(
                "AI_PROVIDER_API_KEYS 包含未定义的提供商："
                + ", ".join(sorted(unknown_keys))
            )
        known = {"default", *provider_ids}
        if unknown := self.ai_proxy_providers - known:
            raise ValueError("AI_PROXY_PROVIDERS 引用了未知提供商：" + ", ".join(sorted(unknown)))
        for field_name in (
            "ai_default_provider",
            "ai_light_provider",
            "ai_vision_provider",
            "ai_decision_provider",
        ):
            provider_id = getattr(self, field_name)
            if not _PROVIDER_ID_RE.fullmatch(provider_id) or provider_id not in known:
                raise ValueError(f"{field_name.upper()} 引用了未知提供商：{provider_id}")
        return self


class AIChatConfig(LLMRoutingConfig):
    """AI 服务配置，字段从 .env / 环境变量读取。"""

    # AI 是可选能力，确定性 RPG 部署无需配置密钥也可启动。
    # SecretStr keeps NoneBot's startup configuration dump from printing the
    # raw credential while remaining backward compatible with tests and
    # callers that assign a plain string at runtime.
    ai_api_key: Optional[SecretStr] = Field(default=None, repr=False)
    ai_base_url: str = "https://token-plan-cn.xiaomimimo.com/v1"
    ai_model: str = "mimo-v2.5-pro"
    ai_max_tokens: int = 1024  # 单次生成的最大 token 数


ai_config = get_plugin_config(AIChatConfig)

# 仅在实际发起 AI 请求时构造 SDK 客户端。缓存键只保留密钥摘要。
_client_pool: dict[tuple[str, str, str, bool], AsyncOpenAI] = {}


def _record_ai_metric(
    operation: str, outcome: str, started: float, error_kind: str = ""
) -> None:
    """把 LLM 调用观测写入进程指标；指标故障不影响调用方。

    请求结果仍按 outcome 记；降级原因用细分后的 ``error_kind``（限流/服务端/密钥…），
    都是固定的几个词，不会撑大标签基数。
    """

    try:
        from .metrics import record_ai_degradation, record_ai_request

        record_ai_request(
            operation,
            outcome,
            max(time.perf_counter() - started, 0.0),
        )
        if outcome != "success":
            record_ai_degradation("llm", error_kind or outcome)
    except Exception:  # noqa: BLE001
        logger.debug("AI 指标更新失败", exc_info=True)


def _usage_value(value: object, name: str, alternate: str = "") -> object:
    item = value.get(name) if isinstance(value, dict) else getattr(value, name, None)
    if item is None and alternate:
        return _usage_value(value, alternate)
    return item


def _prompt_cache_usage(usage: object | None) -> tuple[int | None, int | None]:
    """Return provider-reported prompt cache hit/miss token counts.

    DeepSeek exposes ``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens``
    directly on ``usage``. OpenAI-compatible endpoints commonly expose only
    ``prompt_tokens_details.cached_tokens``; in that case the miss count can be
    derived from total prompt tokens without changing billing semantics.
    """

    if usage is None:
        return None, None
    prompt_tokens = _usage_value(usage, "prompt_tokens", "input_tokens")
    deepseek_hit = _usage_value(usage, "prompt_cache_hit_tokens")
    deepseek_miss = _usage_value(usage, "prompt_cache_miss_tokens")
    if isinstance(deepseek_hit, int) or isinstance(deepseek_miss, int):
        return (
            int(deepseek_hit) if isinstance(deepseek_hit, int) else None,
            int(deepseek_miss) if isinstance(deepseek_miss, int) else None,
        )
    details = _usage_value(usage, "prompt_tokens_details", "input_tokens_details")
    cached = _usage_value(details, "cached_tokens") if details else None
    hit = int(cached) if isinstance(cached, int) else None
    miss = (
        max(int(prompt_tokens) - hit, 0)
        if isinstance(prompt_tokens, int) and hit is not None
        else None
    )
    return hit, miss


def usage_tokens(response: object | None) -> dict[str, int]:
    """同一份用量用于指标、回合预算和调试。未报告与报告为零分开。"""
    usage = _usage_value(response, "usage")
    if usage is None:
        return {}
    hit, miss = _prompt_cache_usage(usage)
    inputs = _usage_value(usage, "prompt_tokens_details", "input_tokens_details")
    outputs = _usage_value(usage, "completion_tokens_details", "output_tokens_details")
    values = {
        "prompt_tokens": _usage_value(usage, "prompt_tokens", "input_tokens"),
        "completion_tokens": _usage_value(usage, "completion_tokens", "output_tokens"),
        "total_tokens": _usage_value(usage, "total_tokens"),
        "cached_tokens": hit,
        "cache_miss_tokens": miss,
        "cache_write_tokens": _usage_value(inputs, "cache_write_tokens"),
        "reasoning_tokens": _usage_value(outputs, "reasoning_tokens"),
    }
    return {key: value for key, value in values.items() if isinstance(value, int)}


def _record_ai_usage(operation: str, response: object) -> None:
    """记录兼容端点可选的 usage；字段缺失时保持静默。"""

    try:
        from .metrics import record_ai_tokens

        usage = usage_tokens(response)
        for source, key in (
            ("input", "prompt_tokens"),
            ("output", "completion_tokens"),
            ("cached", "cached_tokens"),
            ("cache_miss", "cache_miss_tokens"),
            ("cache_write", "cache_write_tokens"),
        ):
            if (value := usage.get(key, 0)) > 0:
                record_ai_tokens(operation, source, value)
    except Exception:  # noqa: BLE001
        logger.debug("AI token 指标更新失败", exc_info=True)


def _secret_value(value: object) -> str | None:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@dataclass(frozen=True, slots=True)
class LLMRequestConfig:
    """一次任务调用最终使用的模型档位和请求参数。"""

    task: LLMTask
    profile: LLMProfile | Literal["decision"]
    provider: str
    model: str
    thinking: ThinkingMode
    multimodal: MultimodalMode
    reasoning_effort: ReasoningEffort = "auto"
    api: Literal["chat", "responses", "decisions"] = "chat"

    @property
    def extra_body(self) -> dict[str, Any] | None:
        from .deepseek import PROVIDER

        body: dict[str, Any] = {}
        if self.thinking != "auto":
            body["thinking"] = {"type": self.thinking}
        if self.provider == PROVIDER:
            body["safety_check"] = {"level": "high"}
        return body or None

    @property
    def reasoning_kwargs(self) -> dict[str, Any]:
        """``reasoning_effort`` 请求参数；auto 时不发送，兼容不认识它的端点。"""

        if self.reasoning_effort == "auto":
            return {}
        return {"reasoning_effort": self.reasoning_effort}


def _max_tokens_kwargs(max_tokens: Optional[int]) -> dict[str, Any]:
    """None 用全局 AI_MAX_TOKENS；NO_OUTPUT_LIMIT 不发送 max_tokens。"""

    if max_tokens == NO_OUTPUT_LIMIT:
        return {}
    return {
        "max_tokens": max_tokens if max_tokens is not None else ai_config.ai_max_tokens
    }


def _configured_text(field_name: str) -> str:
    return str(getattr(ai_config, field_name, "") or "").strip()


def resolve_llm_request(task: LLMTask = "core_chat") -> LLMRequestConfig:
    """按任务解析模型档位、推理策略和多模态能力。"""

    from .deepseek import MODEL, PROVIDER, in_dialogue_turn

    if task == "agent_dialogue" and in_dialogue_turn():
        thinking = ai_config.agent_dialogue_thinking
        return LLMRequestConfig(
            task=task,
            profile="default",
            provider=PROVIDER,
            model=MODEL,
            thinking="disabled" if thinking == "inherit" else thinking,
            multimodal="supported",
        )

    task_effort: TaskReasoningEffort = "inherit"
    if task == "core_chat":
        profile: LLMProfile = "default"
        task_thinking: TaskThinkingMode = "inherit"
    else:
        profile = getattr(ai_config, f"{task}_llm_profile")
        task_thinking = getattr(ai_config, f"{task}_thinking")
        task_effort = getattr(ai_config, f"{task}_reasoning_effort", "inherit")

    api = ai_config.ai_default_api
    if profile == "light":
        configured_model = _configured_text("ai_light_model")
        model = configured_model or ai_config.ai_model
        provider = (
            ai_config.ai_light_provider
            if configured_model
            else ai_config.ai_default_provider
        )
        if configured_model:
            api = ai_config.ai_light_api
        global_thinking = ai_config.ai_light_thinking
        global_effort: ReasoningEffort = ai_config.ai_light_reasoning_effort
        multimodal = ai_config.ai_light_multimodal
    elif profile == "vision":
        configured_model = _configured_text("ai_vision_model")
        implied = "" if configured_model else implied_vision_model()
        model = configured_model or implied or ai_config.ai_model
        provider = (
            ai_config.ai_vision_provider
            if configured_model
            else ai_config.ai_default_provider
        )
        if configured_model:
            api = ai_config.ai_vision_api
        global_thinking = ai_config.ai_vision_thinking
        global_effort = ai_config.ai_vision_reasoning_effort
        multimodal = "supported"
    else:
        model = ai_config.ai_model
        provider = ai_config.ai_default_provider
        global_thinking = ai_config.ai_default_thinking
        global_effort = ai_config.ai_default_reasoning_effort
        multimodal = ai_config.ai_default_multimodal

    thinking = global_thinking if task_thinking == "inherit" else task_thinking
    return LLMRequestConfig(
        task=task,
        profile=profile,
        provider=provider,
        model=model,
        thinking=thinking,
        multimodal=multimodal,
        reasoning_effort=global_effort if task_effort == "inherit" else task_effort,
        api=api,
    )


def decision_request(task: DecisionTask) -> LLMRequestConfig | None:
    """仅明确开启的场景使用独立决策档位，正文和工具调用仍走生成档位。"""

    if not getattr(ai_config, f"{task}_decisions", False):
        return None
    return LLMRequestConfig(
        task=task,
        profile="decision",
        provider=ai_config.ai_decision_provider,
        model=ai_config.ai_decision_model.strip(),
        thinking="auto",
        multimodal="supported",
        api="decisions",
    )


# 同一服务商里只收文字的对话模型 → 同家的看图模型。没填 AI_VISION_MODEL 时用它当识图模型，
# 免得换成这类对话模型后群聊/私聊一起“看不到图”。填了 AI_VISION_MODEL 就以填的为准。
_IMPLIED_VISION_MODELS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:xiaomi/)?mimo-v2(?:\.5)?-(?:pro|flash)\b", re.IGNORECASE), "mimo-v2.5"),
)


def implied_vision_model() -> str:
    """没配识图模型时，按对话模型推断的同家识图模型；推断不出返回空串。"""

    model = str(ai_config.ai_model or "").strip()
    for pattern, vision in _IMPLIED_VISION_MODELS:
        if pattern.match(model):
            prefix = "xiaomi/" if model.lower().startswith("xiaomi/") else ""
            return prefix + vision
    return ""


def vision_model_configured() -> bool:
    """识图任务所选档位是否有可用且未声明不支持图片的模型。"""

    request = resolve_llm_request("agent_image")
    if request.profile == "vision":
        return bool(
            _configured_text("ai_vision_model") or implied_vision_model()
        ) and get_client(
            request.provider
        ) is not None
    return (
        request.multimodal != "unsupported"
        and bool(request.model.strip())
        and get_client(request.provider) is not None
    )


def resolve_provider(provider_id: str = "default") -> tuple[str, str | None]:
    """解析提供商的 Base URL 和密钥；密钥缺失时返回 ``None``。"""

    from .deepseek import BASE_URL, PROVIDER, api_key

    if provider_id == PROVIDER:
        return BASE_URL, api_key()
    if provider_id == "default":
        return ai_config.ai_base_url, _secret_value(ai_config.ai_api_key)
    provider = next(
        (item for item in ai_config.ai_providers if item.id == provider_id), None
    )
    if provider is None:
        return "", None
    return provider.base_url, _secret_value(
        ai_config.ai_provider_api_keys.get(provider_id)
    )


def _new_client(
    base_url: str, api_key: str, *, proxy_pool: bool, retry: bool
) -> AsyncOpenAI:
    options: dict[str, Any] = {}
    if proxy_pool:
        if urlparse(base_url).scheme != "https":
            raise ValueError("使用代理池时提供商必须配置 HTTPS")
        proxy = _secret_value(ai_config.ai_proxy_url) or "http://llm-proxy:7890"
        try:
            options["http_client"] = DefaultAsyncHttpxClient(
                proxy=proxy, trust_env=False, follow_redirects=False,
            )
        except ValueError:
            raise ValueError("AI_PROXY_URL 格式不正确") from None
    if not retry:
        options["max_retries"] = 0
    return AsyncOpenAI(api_key=api_key, base_url=base_url, **options)


def get_client(provider_id: str = "default") -> Optional[AsyncOpenAI]:
    """返回指定提供商的共享客户端；未配置密钥时返回 ``None``。"""

    resolved_base_url, resolved_key = resolve_provider(provider_id)
    if not resolved_key:
        return None
    key_digest = hashlib.sha256(resolved_key.encode("utf-8")).hexdigest()
    proxy_pool = provider_id in ai_config.ai_proxy_providers
    pool_key = (provider_id, resolved_base_url, key_digest, proxy_pool)
    pooled = _client_pool.get(pool_key)
    if pooled is not None:
        return pooled
    from .deepseek import PROVIDER

    created = _new_client(
        resolved_base_url, resolved_key, proxy_pool=proxy_pool, retry=provider_id != PROVIDER
    )
    _client_pool[pool_key] = created
    return created


async def test_llm_connection(
    *, base_url: str, api_key: str, model: str, timeout: float = 10.0,
    api: Literal["chat", "responses", "decisions"] = "chat", proxy_pool: bool = False,
) -> float:
    """用极短补全验证一组草稿配置，返回毫秒耗时。"""

    started = time.perf_counter()
    async with _new_client(base_url, api_key, proxy_pool=proxy_pool, retry=False) as client:
        if api == "decisions":
            questions: list[Any] = [
                {"type": "predicate", "name": "ok", "instructions": "Is the input OK?"}
            ]
            decision = await asyncio.wait_for(
                client.decisions.create(model=model, input="OK", questions=questions),
                timeout=timeout,
            )
            valid = _decision_values(decision.answers, questions) is not None
        elif api == "responses":
            response = await asyncio.wait_for(
                client.responses.create(
                    model=model, input="Reply with OK.", store=False, max_output_tokens=128
                ),
                timeout=timeout,
            )
            valid = (
                not response.error and response.status in {None, "completed"}
                and bool(response.output_text.strip())
            )
        else:
            chat = await asyncio.wait_for(
                client.chat.completions.create(
                    model=model, messages=[{"role": "user", "content": "Reply with OK."}],
                    stream=False, max_tokens=8,
                ),
                timeout=timeout,
            )
            valid = bool(chat.choices and (chat.choices[0].message.content or "").strip())
        if not valid:
            raise ValueError("已连接到提供商，但没有收到有效结果，请核对协议与模型")
    return max(time.perf_counter() - started, 0.0) * 1000


# 非流式补全的并发上限：防止满桌 AI 的并发决策饿死 /对话 等交互调用
_COMPLETION_CONCURRENCY = asyncio.Semaphore(6)
# 后台调用（记忆整理、主动发言、私聊后台小助手）另有一道更窄的闸：它们最多同时占
# ``BACKGROUND_SLOTS`` 个名额，剩下的永远留给有人在等回复的实时回合。
# 没有这道闸时，几十个后台小助手会把 6 个名额排满，聊天请求在队列里就超时了。
BACKGROUND_SLOTS = 4
_BACKGROUND_CONCURRENCY = asyncio.Semaphore(BACKGROUND_SLOTS)
LLMPriority = Literal["interactive", "background"]
_BACKGROUND_TASKS: frozenset[str] = frozenset({"agent_memory", "agent_proactive"})
# 本次调用的并发车道；调用方不显式传 ``priority`` 时按它来（再退到按 task 判断）。
_PRIORITY: ContextVar[str] = ContextVar("yawn_llm_priority", default="")
_LANE_STATS: dict[str, dict[str, float]] = {
    lane: {"calls": 0, "queued": 0, "queue_timeouts": 0, "wait_ms_total": 0.0, "wait_ms_max": 0.0}
    for lane in ("interactive", "background")
}
# 排队超过这么久才算“排过队”（协程切换本身也要几十微秒）。
_QUEUED_THRESHOLD_MS = 5.0


@contextmanager
def background_priority() -> Iterator[None]:
    """这段代码里发起的模型调用都走后台车道（整条后台任务包一层即可）。"""

    token = _PRIORITY.set("background")
    try:
        yield
    finally:
        _PRIORITY.reset(token)


def resolve_priority(task: str, priority: Optional[str] = None) -> str:
    """显式参数 > 当前任务绑定的车道 > 按 task 的默认值。"""

    chosen = priority or _PRIORITY.get()
    if chosen in ("interactive", "background"):
        return chosen
    return "background" if task in _BACKGROUND_TASKS else "interactive"


def concurrency_snapshot() -> dict[str, Any]:
    """两条车道的排队统计（进程启动以来），供诊断页和测试读取。"""

    lanes: dict[str, Any] = {}
    for lane, stats in _LANE_STATS.items():
        calls = int(stats["calls"])
        lanes[lane] = {
            "calls": calls,
            "queued": int(stats["queued"]),
            "queue_timeouts": int(stats["queue_timeouts"]),
            "avg_wait_ms": round(stats["wait_ms_total"] / calls, 1) if calls else 0.0,
            "max_wait_ms": round(stats["wait_ms_max"], 1),
        }
    return {"background_slots": BACKGROUND_SLOTS, "lanes": lanes}


def _note_wait(lane: str, waited_ms: float, *, timed_out: bool = False) -> None:
    stats = _LANE_STATS.get(lane)
    if stats is None:
        return
    stats["calls"] += 1
    stats["wait_ms_total"] += waited_ms
    stats["wait_ms_max"] = max(stats["wait_ms_max"], waited_ms)
    if waited_ms >= _QUEUED_THRESHOLD_MS:
        stats["queued"] += 1
    if timed_out:
        stats["queue_timeouts"] += 1


@asynccontextmanager
async def _completion_slot(
    timeout: float, *, priority: str = "interactive"
) -> AsyncIterator[float]:
    """获取并发名额；排队时间计入调用方总超时，产出剩余可用于请求的秒数。

    排队超时抛出 ``asyncio.TimeoutError``，与请求超时走同一降级分支。
    后台调用先过后台闸再拿全局名额；两把都在同一个期限内等。
    """
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + timeout
    background = priority == "background"
    held_background = False
    held_global = False
    try:
        try:
            if background:
                await asyncio.wait_for(_BACKGROUND_CONCURRENCY.acquire(), timeout=timeout)
                held_background = True
            await asyncio.wait_for(
                _COMPLETION_CONCURRENCY.acquire(),
                timeout=max(deadline - loop.time(), 0.0),
            )
            held_global = True
        except asyncio.TimeoutError:
            _note_wait(priority, (loop.time() - started) * 1000, timed_out=True)
            raise
        _note_wait(priority, (loop.time() - started) * 1000)
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise asyncio.TimeoutError
        yield remaining
    finally:
        if held_global:
            _COMPLETION_CONCURRENCY.release()
        if held_background:
            _BACKGROUND_CONCURRENCY.release()


# 失败原因细分（``LLMToolCompletionResult.error_kind`` / ``last_completion_error_kind``）。
# ``outcome`` 仍是原来那几类（success/timeout/empty/error/…），老调用方不用改。
RETRYABLE_ERROR_KINDS: frozenset[str] = frozenset(
    {"timeout", "empty", "rate_limited", "server", "connection", "unknown"}
)
_CONTEXT_LENGTH_MARKERS = (
    "context length",
    "context_length",
    "maximum context",
    "context window",
    "too many tokens",
    "reduce the length",
    "string too long",
)


def classify_llm_error(exc: BaseException) -> str:  # noqa: C901, PLR0911
    """把服务商异常归成一类：决定值不值得原样再试一次，也给诊断页一个说得清的原因。

    只看异常类型、HTTP 状态码和服务商自己的报错文字，不碰用户消息。
    """

    if isinstance(exc, asyncio.TimeoutError):
        return "timeout"
    if isinstance(exc, APITimeoutError):
        return "timeout"
    if isinstance(exc, APIConnectionError):
        return "connection"
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status == 429:
        # 余额/额度用完也常是 429，但等一下再试没有用。
        if "insufficient" in text or "quota" in text or "balance" in text:
            return "quota"
        return "rate_limited"
    if status in {401, 403}:
        return "auth"
    if status == 402:
        return "quota"
    if status in {400, 413, 422}:
        if status == 413 or any(marker in text for marker in _CONTEXT_LENGTH_MARKERS):
            return "context_length"
        return "bad_request"
    if status == 404:
        return "bad_request"
    if status in {408, 409}:
        return "server"
    if isinstance(status, int) and status >= 500:
        return "server"
    return "unknown"


# 请求观察者：每次非流式补全结束后收到“实际发给服务商的请求 + 回复”。
# Agent 用它把真实完整提示词挂进执行追踪；观察者异常一律吞掉，绝不影响调用。
RequestObserver = Callable[[dict[str, Any]], None]
_REQUEST_OBSERVERS: list[RequestObserver] = []


def add_request_observer(observer: RequestObserver) -> None:
    if observer not in _REQUEST_OBSERVERS:
        _REQUEST_OBSERVERS.append(observer)


def remove_request_observer(observer: RequestObserver) -> None:
    if observer in _REQUEST_OBSERVERS:
        _REQUEST_OBSERVERS.remove(observer)


def _notify_request_observers(record: dict[str, Any]) -> None:
    for observer in _REQUEST_OBSERVERS:
        try:
            observer(record)
        except Exception:  # noqa: BLE001, PERF203
            logger.opt(exception=True).debug("LLM 请求观察者异常（已忽略）")


def _observe(
    *,
    kind: str,
    task: str,
    request: "LLMRequestConfig | None",
    create_kwargs: dict[str, Any] | None,
    response: object,
    outcome: str,
    started: float,
    timeout: float,
    error_kind: str = "",
    priority: str = "",
) -> None:
    if not _REQUEST_OBSERVERS:
        return
    kwargs = dict(create_kwargs or {})
    messages = kwargs.pop("messages", None)
    if "input" in kwargs:
        messages = [item for item in kwargs.pop("input") if item.get("type") != "reasoning"]

    _notify_request_observers(
        {
            "kind": kind,
            "task": task,
            "provider": request.provider if request is not None else None,
            "profile": request.profile if request is not None else None,
            "model": request.model if request is not None else None,
            "messages": messages,
            "api": request.api if request else None,
            "tools": kwargs.pop("tools", None),
            "params": kwargs,
            "timeout": timeout,
            "response": response,
            "outcome": outcome,
            "error_kind": error_kind,
            "priority": priority,
            "duration_ms": max(time.perf_counter() - started, 0.0) * 1000,
        }
    )


# 最近一次 ``complete()`` 的结果分类（success/timeout/empty/not_configured/error）；
# 按 asyncio 任务隔离，供只拿到 None 的调用方写出可诊断的失败原因。
_LAST_COMPLETION_OUTCOME: ContextVar[str] = ContextVar(
    "yawn_llm_last_completion_outcome", default=""
)


def last_completion_outcome() -> str:
    """返回当前任务里最近一次非流式补全的结果分类；从未调用时为空串。"""

    return _LAST_COMPLETION_OUTCOME.get()


_LAST_COMPLETION_ERROR_KIND: ContextVar[str] = ContextVar(
    "yawn_llm_last_completion_error_kind", default=""
)


def last_completion_error_kind() -> str:
    """最近一次 ``complete()`` 没拿到回复的细分原因（见 ``classify_llm_error``）；成功时为空串。"""

    return _LAST_COMPLETION_ERROR_KIND.get()


def _error_kind_for(outcome: str, error_kind: str) -> str:
    """没有异常可分类的失败（空回复、没配密钥、被取消）直接用 outcome 当原因。"""

    if outcome == "success":
        return ""
    return error_kind or ("unknown" if outcome == "error" else outcome)


async def complete(
    messages: list[ChatCompletionMessageParam],
    *,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    timeout: float = 25.0,
    task: LLMTask = "core_chat",
    response_format: dict[str, Any] | None = None,
    multimodal: bool = False,
    priority: Optional[LLMPriority] = None,
) -> Optional[str]:
    """非流式补全：返回完整回复文本；失败/超时/空回复返回 None。

    ``priority`` 选并发车道：``background`` 的调用最多占 ``BACKGROUND_SLOTS`` 个名额；
    不传时按 ``background_priority()`` 绑定或 task 的默认值。
    """
    result = await complete_with_tools_result(
        messages, None, max_tokens=max_tokens, temperature=temperature, timeout=timeout,
        task=task, response_format=response_format, multimodal=multimodal, priority=priority,
    )
    _LAST_COMPLETION_OUTCOME.set(result.outcome)
    _LAST_COMPLETION_ERROR_KIND.set(result.error_kind)
    return (result.message.content or "").strip() or None if result.message else None


def _in_range(value: object, upper: int) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= upper


def _decision_values(
    answers: list[Any], questions: list[dict[str, Any]]
) -> dict[str, float | bool | str] | None:
    """按名称核对整批答案。拒答、缺项、越界或重复都不视为肯定判断。"""

    expected = {q["name"]: q for q in questions}
    values: dict[str, float | bool | str] = {}
    for answer in answers:
        question = expected.pop(answer.name, None)
        if not question or answer.type != question["type"]:
            return None
        if answer.type == "predicate" and _in_range(answer.probability, 1):
            values[answer.name] = answer.probability
        elif answer.type == "choice" and isinstance(answer.choice, (str, bool)) and answer.choice in [
            option["value"] for option in question["choices"]
        ]:
            values[answer.name] = answer.choice
        elif answer.type == "score" and _in_range(answer.score, len(question["levels"]) - 1):
            values[answer.name] = answer.score
        else:
            return None
    return values if not expected and len(values) == len(questions) else None


async def decide(
    request: LLMRequestConfig, messages: list[dict[str, Any]],
    questions: list[dict[str, Any]], *, timeout: float = 12.0,
) -> dict[str, float | bool | str] | None:
    """批量判定共享输入，复用生成请求的超时、并发、用量与诊断边界。"""

    started = time.perf_counter()
    lane = resolve_priority(request.task)
    outcome, error_kind = "error", ""
    response = None
    params: dict[str, Any] = {}
    try:
        client = get_client(request.provider)
        if not client or request.api != "decisions" or not questions:
            outcome = "not_configured"
            return None
        params = {
            "model": request.model, "questions": questions,
            "input": llm_openai.input_items(messages),
        }
        params["prompt_cache_key"] = llm_openai.prefix_key(
            request.task, request.model, messages, settings=params
        )
        async with _completion_slot(timeout, priority=lane) as remaining:
            response = await asyncio.wait_for(
                client.decisions.create(**params), timeout=remaining
            )
        _record_ai_usage(request.task, response)
        values = _decision_values(response.answers, questions)
        outcome = "success" if values is not None else "empty"
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except Exception as exc:  # noqa: BLE001
        error_kind = classify_llm_error(exc)
        if error_kind == "timeout":
            outcome = "timeout"
        logger.warning(f"决策请求失败（task={request.task}, model={request.model}, 原因={error_kind}）")
        return None
    else:
        return values
    finally:
        error_kind = _error_kind_for(outcome, error_kind)
        _LAST_COMPLETION_OUTCOME.set(outcome)
        _LAST_COMPLETION_ERROR_KIND.set(error_kind)
        _record_ai_metric(request.task, outcome, started, error_kind)
        _observe(
            kind="decisions", task=request.task, request=request, create_kwargs=params,
            response=response, outcome=outcome, started=started, timeout=timeout,
            error_kind=error_kind, priority=lane,
        )


# 拒收过 tool_choice 的模型（进程内记住，避免每轮都先失败一次）。
_TOOL_CHOICE_UNSUPPORTED: set[tuple[str, str, str]] = set()


def _without_tool_choice(
    tools: list[ChatCompletionToolParam], tool_choice: object
) -> list[ChatCompletionToolParam]:
    """不能用 tool_choice 时的等价工具表：none → 不带工具；指定函数 → 只带它。"""

    if isinstance(tool_choice, dict):
        name = str((tool_choice.get("function") or {}).get("name") or "")
        return [
            tool
            for tool in tools
            if str((tool.get("function") or {}).get("name") or "") == name  # pyright: ignore[reportAttributeAccessIssue]
        ]
    if tool_choice == "none":
        return []
    return tools


def _looks_like_tool_choice_unsupported(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    return (status in {400, 422} or status is None) and "tool_choice" in text


@dataclass(frozen=True, slots=True)
class LLMToolCompletionResult:
    """工具补全的消息与只读诊断元数据。"""

    message: ChatCompletionMessage | None
    finish_reason: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cached_tokens: int | None
    cache_miss_tokens: int | None
    outcome: str
    duration_ms: float
    # 没拿到回复时的细分原因：timeout / empty / rate_limited / server / connection /
    # auth / quota / bad_request / context_length / not_configured / cancelled / unknown。
    error_kind: str = ""

    @property
    def retryable(self) -> bool:
        """原样再请求一次有没有意义：上游抖动值得，密钥错/请求非法/上下文超长不值得。"""

        return self.message is None and self.error_kind in RETRYABLE_ERROR_KINDS


def _tool_completion_result(
    *,
    message: ChatCompletionMessage | None,
    finish_reason: object = None,
    response: object = None,
    outcome: str,
    started: float,
    error_kind: str = "",
) -> LLMToolCompletionResult:
    usage = usage_tokens(response)
    return LLMToolCompletionResult(
        message=message,
        finish_reason=str(finish_reason) if finish_reason is not None else None,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        cached_tokens=usage.get("cached_tokens"),
        cache_miss_tokens=usage.get("cache_miss_tokens"),
        outcome=outcome,
        duration_ms=max(time.perf_counter() - started, 0.0) * 1000,
        error_kind=_error_kind_for(outcome, error_kind),
    )


async def complete_with_tools_result(  # noqa: C901, PLR0911, PLR0912, PLR0915
    messages: list[ChatCompletionMessageParam],
    tools: list[ChatCompletionToolParam] | None,
    *,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    timeout: float = 40.0,
    task: LLMTask = "core_chat",
    response_format: dict[str, Any] | None = None,
    multimodal: bool = False,
    raise_on_unsupported: bool = False,
    tool_choice: str | dict[str, Any] | None = None,
    priority: Optional[LLMPriority] = None,
    observe_payload: bool = True,
) -> LLMToolCompletionResult:
    """带工具调用的非流式补全，并返回 WebUI 可展示的诊断元数据。

    面向 agentic 场景（如跑团 KP 通过 tool_call 驱动系统判定）。失败、
    超时或空回复通过 outcome 和空 message 表达；成功时保留原始 message，
    供调用方读取 content/tool_calls，并额外返回结束原因、Token 与耗时。

    ``tool_choice`` 用来在**不换工具表**的前提下限制这一轮（``"none"`` 不许调工具、
    指定函数则必须调它）：工具表是请求前缀的一部分，换掉它会让服务商的前缀缓存整段
    失效。端点拒收 ``tool_choice`` 时记住这个模型，本次和以后都退回旧做法
    （``"none"`` → 不带工具；指定函数 → 只带那一个工具）。
    ``observe_payload=False`` 保留指标，但不捕获请求/响应或上游异常详情。
    """
    from .deepseek import PROVIDER, REFUSAL, is_input_refusal

    started = time.perf_counter()
    outcome = "error"
    error_kind = ""
    lane = resolve_priority(task, priority)
    extra: dict[str, Any] = {}
    if temperature is not None:
        extra["temperature"] = temperature
    request: LLMRequestConfig | None = None
    create_kwargs: dict[str, Any] | None = None
    response: Any = None
    try:
        request = resolve_llm_request(task)
        llm_client = get_client(request.provider)
        if llm_client is None:
            outcome = "not_configured"
            logger.warning(
                f"LLM 提供商未配置密钥（task={task}, provider={request.provider}）"
            )
            return _tool_completion_result(
                message=None, outcome=outcome, started=started
            )
        route = (request.provider, request.api, request.model)
        if tool_choice is not None and tools and route in _TOOL_CHOICE_UNSUPPORTED:
            tools = _without_tool_choice(tools, tool_choice)
            tool_choice = None
        create_kwargs = {
            "model": request.model,
            "messages": messages,
            # OpenAI 官方及多数兼容端点对空 tools 数组直接 400；
            # 无工具场景（如主动发言）不传该参数。
            **({"tools": tools} if tools else {}),
            **({"tool_choice": tool_choice} if tool_choice is not None and tools else {}),
            "stream": False,
            **_max_tokens_kwargs(max_tokens),
            **request.reasoning_kwargs,
            **({"response_format": response_format} if response_format else {}),
            **(
                {"extra_body": request.extra_body}
                if request.extra_body is not None
                else {}
            ),
            **extra,
        }
        try:
            async with _completion_slot(timeout, priority=lane) as remaining:
                if request.api == "responses":
                    create_kwargs = llm_openai.response_args(task, create_kwargs)
                    raw = await asyncio.wait_for(
                        llm_client.responses.create(**create_kwargs), timeout=remaining
                    )
                    if raw.error or raw.status in {"failed", "cancelled", "queued", "in_progress"}:
                        _record_ai_usage(task, raw)
                        error_kind = "server" if raw.status == "failed" else "incomplete"
                        return _tool_completion_result(
                            message=None, outcome=outcome, started=started,
                            response=raw, error_kind=error_kind,
                        )
                    response = llm_openai.response_completion(raw)
                else:
                    response = await asyncio.wait_for(
                        llm_client.chat.completions.create(**create_kwargs),
                        timeout=remaining,
                    )
                _record_ai_usage(task, response)
        except asyncio.TimeoutError:
            outcome = "timeout"
            logger.warning(
                f"LLM 工具补全超时（task={task}, model={request.model}, "
                f"timeout={timeout}s）",
                exc_info=observe_payload and request.provider != PROVIDER,
            )
            return _tool_completion_result(
                message=None, outcome=outcome, started=started
            )
        except OpenAIError as exc:
            if request.provider == PROVIDER and is_input_refusal(
                getattr(exc, "status_code", None), str(exc)
            ):
                outcome = "refused"
                return _tool_completion_result(
                    message=ChatCompletionMessage(role="assistant", content=REFUSAL),
                    finish_reason="content_filter",
                    outcome=outcome,
                    started=started,
                )
            if multimodal and _looks_like_multimodal_unsupported(exc):
                outcome = "unsupported_multimodal"
                if raise_on_unsupported:
                    raise LLMMultimodalUnsupportedError(str(exc)) from exc
            elif tools and tool_choice is not None and _looks_like_tool_choice_unsupported(exc):
                # 端点不认 tool_choice：记住，换回旧做法再请求一次。
                _TOOL_CHOICE_UNSUPPORTED.add(route)
                logger.warning(
                    f"模型 {request.model} 不支持 tool_choice，改为换工具表的旧做法"
                )
                return await complete_with_tools_result(
                    messages,
                    _without_tool_choice(tools, tool_choice),
                    max_tokens=max_tokens,
                    temperature=temperature,
                    timeout=max(0, timeout - (time.perf_counter() - started)),
                    task=task,
                    response_format=response_format,
                    multimodal=multimodal,
                    raise_on_unsupported=raise_on_unsupported,
                    priority=priority,
                    observe_payload=observe_payload,
                )
            else:
                error_kind = classify_llm_error(exc)
            logger.warning(
                f"LLM 工具补全失败（task={task}, model={request.model}, "
                f"timeout={timeout}s, 原因={error_kind or outcome}）",
                exc_info=observe_payload and request.provider != PROVIDER,
            )
            return _tool_completion_result(
                message=None, outcome=outcome, started=started, error_kind=error_kind
            )
        if not response.choices:
            outcome = "empty"
            logger.warning(f"LLM 未返回任何 choice（task={task}, model={request.model}）")
            return _tool_completion_result(
                message=None, outcome=outcome, started=started, response=response
            )
        choice = response.choices[0]
        message = choice.message
        if choice.finish_reason == "content_filter" or getattr(message, "refusal", None):
            outcome = "refused"
            return _tool_completion_result(
                message=ChatCompletionMessage(role="assistant", content=REFUSAL)
                if request.provider == PROVIDER else None,
                finish_reason=choice.finish_reason,
                response=response,
                outcome=outcome,
                started=started,
            )
        content = (message.content or "").strip()
        calls = getattr(message, "tool_calls", None)
        if calls and (
            choice.finish_reason == "length"
            or len({call.id for call in calls if call.id}) != len(calls)
        ):
            outcome, error_kind = "error", "invalid_tool_calls"
            return _tool_completion_result(
                message=None, finish_reason=choice.finish_reason, response=response,
                outcome=outcome, started=started, error_kind=error_kind,
            )
        if not content and (not calls or tools is None):
            outcome = "empty"
            # 既无文本又无工具调用：推理截断或端点异常，留诊断信息
            logger.warning(
                f"LLM 工具补全返回空内容"
                f"（task={task}, model={request.model}, finish_reason={choice.finish_reason}）"
            )
            return _tool_completion_result(
                message=None,
                finish_reason=choice.finish_reason,
                response=response,
                outcome=outcome,
                started=started,
            )
        outcome = "success"
        logger.debug(
            f"LLM 工具补全成功（task={task}, model={request.model}, "
            f"tool_calls={len(calls or [])}, 文本长度={len(content)}）"
        )
        return _tool_completion_result(
            message=message,
            finish_reason=choice.finish_reason,
            response=response,
            outcome=outcome,
            started=started,
        )
    except LLMMultimodalUnsupportedError:
        raise
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except Exception:  # noqa: BLE001
        outcome = "error"
        logger.warning(
            "LLM 工具补全发生未预期异常（task=%s）",
            task,
            exc_info=observe_payload,
        )
        return _tool_completion_result(message=None, outcome=outcome, started=started)
    finally:
        _record_ai_metric(task, outcome, started, _error_kind_for(outcome, error_kind))
        if observe_payload:
            _observe(
                kind="tools" if tools is not None else "complete",
                task=task,
                request=request,
                create_kwargs=create_kwargs,
                response=None if outcome == "refused" else response,
                outcome=outcome,
                started=started,
                timeout=timeout,
                error_kind=_error_kind_for(outcome, error_kind),
                priority=lane,
            )
    return _tool_completion_result(message=None, outcome=outcome, started=started)


async def complete_with_tools(
    messages: list[ChatCompletionMessageParam],
    tools: list[ChatCompletionToolParam],
    *,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    timeout: float = 40.0,
    task: LLMTask = "core_chat",
    response_format: dict[str, Any] | None = None,
    multimodal: bool = False,
    raise_on_unsupported: bool = False,
    priority: Optional[LLMPriority] = None,
) -> Optional[ChatCompletionMessage]:
    """兼容现有调用方，只返回完整 message（含 tool_calls）。"""

    result = await complete_with_tools_result(
        messages,
        tools,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout=timeout,
        task=task,
        response_format=response_format,
        multimodal=multimodal,
        raise_on_unsupported=raise_on_unsupported,
        priority=priority,
    )
    return result.message


class LLMMultimodalUnsupportedError(RuntimeError):
    """The selected endpoint/model explicitly rejected image input."""


def _looks_like_multimodal_unsupported(error: BaseException) -> bool:
    text = str(error).lower()
    markers = (
        "multimodal",
        "vision",
        "image_url",
        "image input",
        "does not support image",
        "not support image",
        "images are not supported",
        "unsupported content type",
    )
    return any(marker in text for marker in markers)
