# ruff: noqa: C901, TID252, TC003, E501, PLR0912, PLR0913, PLR0915, PLR0911
"""私聊 Agent 的一轮：人设 + 用户资料 + 工具循环 → 清洗 → 分条发送 → 好感与记忆。

由 ``ai_chat`` 经 ``private_chat_bridge`` 调用（父插件串行队列保证同一用户不并发）。
返回实际送达的文本，ai_chat 负责把它写进对话历史；返回 None 表示放弃本轮，
ai_chat 会退回原来的纯对话，所以这里任何“不确定”的情况都应返回 None 而不是硬答。

约束（AGENTS.md「私聊 Agent」）：

- 所有模型请求不传 max_tokens（``llm.NO_OUTPUT_LIMIT``）；
- 提示词每一段都登记在 ``prompt_sections``（类别 private）；
- 工具只作用于用户本人；写操作成功后立即提交，避免后面模型失败把签到回滚掉；
- “已完成”声明用 ``speech_claims`` 核验；
- 每人每天轮数有上限，超出退回纯对话。

发送走 ``private_delivery``（与群聊同一套节奏分条，外加表情包、虚拟电脑里的图片/文件）；
耗时多步的活由 ``delegate_task`` 派给后台子智能体（``private_tasks`` / ``private_worker``），
做完后 ``report_task`` 拿同一把回合锁跑一轮“汇报轮”，用人设把结果转述给他。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from nonebot import logger

from src.plugins.yawn_core.yawn_agent.adapters.qq.private_delivery import send_qq

from ... import affinity, deepseek, llm
from ...platform.qq_bots import get_qq_bots as get_bots
from ...private_chat_bridge import (
    PrivateTurnRequest,
    private_agent_config,
    turns_today,
)
from ..context.models import now_beijing
from ..prompts.sections import (
    ContentBuilder,
    Span,
    apply_section,
    remember_manifest,
    use_private_user,
)
from ..runtime import deepseek_turn, llm_retry
from ..runtime.log import dbg, dbg_exc
from ..speech.claims import check_action_claims
from ..speech.emotion import emotion_context_state, update_emotion_state
from ..speech.format import normalize_qq_text
from . import rhythm as private_rhythm
from . import turn_taking
from .context import build_private_context, superuser_tool_groups
from .history import latest_session_id
from .memory import schedule_consolidation
from .persona import (
    persona_scope_needed,
    private_persona_prompt,
    resolve_private_persona,
)
from .proactive import reports
from .proactive.turns import OPENING_NOTES, WAKE_BLOCKED_TOOLS
from .prompt import (
    PRIVATE_ATTACHMENT_EXCERPT,
    PRIVATE_ATTACHMENTS_MISSING,
    PRIVATE_ATTACHMENTS_UNREAD,
    PRIVATE_AUTO_HANDOFF,
    PRIVATE_CONTEXT_GUIDE,
    PRIVATE_CONTEXT_HEADER,
    PRIVATE_COORDINATE_NOTICE,
    PRIVATE_COORDINATE_TURN,
    PRIVATE_DELEGATION,
    PRIVATE_FILES_HINT,
    PRIVATE_FINAL_ROUND,
    PRIVATE_HANDOFF_FINDINGS,
    PRIVATE_HANDOFF_NUDGE,
    PRIVATE_JUST_FINISHED,
    PRIVATE_MEDIA,
    PRIVATE_OFFER_WAITING,
    PRIVATE_PERSONA_SCOPE,
    PRIVATE_REPEAT_GUARD,
    PRIVATE_REPLY_CUT,
    PRIVATE_REPORT_NOTICE,
    PRIVATE_REPORT_TURN,
    PRIVATE_RESUMED_NOTE,
    PRIVATE_RHYTHM_MIX,
    PRIVATE_ROLE,
    PRIVATE_RULES,
    PRIVATE_SAFETY,
    PRIVATE_SHARED_ROLE,
    PRIVATE_SHARED_RULES,
    PRIVATE_TEAM,
    PRIVATE_TOOLKITS,
    PRIVATE_TURN_HEADER,
    PRIVATE_TURN_TAKING,
)
from .tools import (
    PrivateToolContext,
    available_tools,
    execute_private_tool,
    has_write_result,
)
from .turn_loop import private_tool_replies, run_private_turn_loop

if TYPE_CHECKING:
    from collections.abc import Callable

    from openai.types.chat import ChatCompletionMessage

    from .delivery import Delivery
    from .turn_loop import PrivateTurnRound

# 私聊里分条的标记，与群聊一致。
SPLIT_MARK = "|||"
MAX_PARTS = 4
COMPLETION_TIMEOUT = 60.0
# 和上一条回复的相似度超过这个就算“复读”（只看 12 字以上的回复）。
REPEAT_SIMILARITY = 0.88
REPEAT_MIN_CHARS = 12
# 单个工具结果进上下文的字符上限（超过的截掉尾部并注明），防止一次搜索把上下文撑爆。
TOOL_RESULT_CHAR_LIMIT = 12000
# 私聊工具名（或“工具.动作”）→ 声明核验用的群聊工具名（共用 speech_claims 的声明族）。
_CLAIM_ALIASES: dict[str, tuple[str, ...]] = {
    "delegate_task": ("delegate_task",),
    "delegate_project": ("delegate_task",),
    "checkin": ("checkin_for_me",),
    "affinity.buy": ("affinity_action",),
    "affinity.use": ("affinity_action",),
    "affinity.gift": ("affinity_action",),
    "my_status.checkin": ("get_my_checkin",),
    "my_status.board": ("get_my_checkin",),
    "reminders.add": ("schedule_task",),
    "reminders.snooze": ("update_scheduled_task",),
    "reminders.cancel": ("cancel_scheduled_task",),
    "reminders.pause": ("update_scheduled_task",),
    "reminders.resume": ("update_scheduled_task",),
    "reminders.edit": ("update_scheduled_task",),
    # 私聊提醒 ↔ 群定时任务一起管：只有 done（真的设好/改好/取消了，不是待确认）才算
    "schedules.add": ("schedule_task",),
    "schedules.edit": ("update_scheduled_task",),
    "schedules.pause": ("update_scheduled_task",),
    "schedules.resume": ("update_scheduled_task",),
    "schedules.cancel": ("cancel_scheduled_task",),
    "my_data.wipe": ("forget_about_me",),
    # 私聊偷图/收藏表情包：只有 stickers.steal 真的入库了才能说“偷到了/收藏好了”
    "stickers.steal": ("steal_sticker", "save_sticker"),
    # 改名 / 删掉自己的表情包、“别存我的图”：真的办成了才能说
    "stickers.rename": ("my_stickers",),
    "stickers.remove": ("my_stickers",),
    "stickers.protect": ("my_stickers",),
    "stickers.unprotect": ("my_stickers",),
    # 群管代办：只有真正执行了（group_manage.<动作>）才允许说“禁言好了/公告发了”
    "group_manage.mute": ("mute_member",),
    "group_manage.unmute": ("unmute_member",),
    "group_manage.whole_mute": ("set_whole_group_mute",),
    "group_manage.announce": ("create_group_announcement",),
    "group_manage.delete_notice": ("delete_group_notice",),
    "group_manage.recall": ("recall_bot_message",),
    "group_manage.essence": ("set_essence_message",),
    "group_manage.kick": ("kick_member",),
    "group_manage.rename": ("set_group_name",),
    "group_manage.card": ("set_group_card",),
    "group_manage.title": ("set_special_title",),
    # 群聊 ↔ 私聊协作：真的发到群里了才能说“在群里帮你问了/转告了”
    "group_bridge.post": ("relay_to_group",),
    "group_bridge.ask": ("relay_to_group",),
}
# 私聊里用户找 Bot 聊一轮给的好感；每日上限见 affinity.SOURCE_RULES。
PRIVATE_CHAT_AFFINITY = 1


@dataclass(slots=True)
class PrivatePromptInput:
    """A transcript supplied by a platform adapter, without a Bot or database."""

    user_input: str
    history: list[dict[str, str]]
    time_note: str = ""
    user_id: int | None = None


@dataclass(frozen=True, slots=True)
class PrivatePromptScope:
    """Prompt-facing capabilities within an existing, isolated private turn."""

    platform_name: str
    persona_prompt: str = ""


def build_messages(
    persona: dict[str, Any],
    context: Any,
    request: PrivateTurnRequest | PrivatePromptInput,
    *,
    computer: bool = False,
    tasks: bool = False,
    turn_style: str = "",
    allow_silence: bool = False,
    just_finished: bool = False,
    round_note: tuple[str, str] | None = None,
    spans_out: list[dict[str, Any]] | None = None,
    meta_out: dict[str, Any] | None = None,
    anchor: bool = True,
    scope: PrivatePromptScope | None = None,
) -> list[dict[str, Any]]:
    """按“越稳定越靠前”拼一轮请求（服务商的前缀缓存只认从头开始完全相同的部分）::

        system#1 角色、人设、规则、能力、资料用法、安全   ← 只随配置/人设变
        system#2 长期资料（称呼、关系、记忆、群里的关系与近况）← 记忆整理后才变
        历史（锚定窗口，起点很多轮不动）                      ← 只在末尾追加
        本条消息
        system#3 本轮资料（时间、签到、待办、附件、刚做完的事）+ 本轮发言方式 ← 每轮都变

    ``context`` 是 ``PrivateContext``（按键分成长期/本轮两层）；传 JSON 字符串时整段当长期资料
    （兼容旧调用）。``round_note`` 是汇报轮/协调轮的说明（分段 id, 文字），放进 system#3。
    ``spans_out`` 写入每个分段的位置（WebUI 高亮）；``meta_out`` 写入分层指纹与历史窗口，
    用来诊断缓存为什么没命中。
    """

    from .cache import layer_digest, private_agent_history

    section = partial(apply_section, scoped_only=True) if scope else apply_section
    core = ContentBuilder()
    role = (
        f"你在 {scope.platform_name} 私聊里和一位用户一对一聊天。" + PRIVATE_SHARED_ROLE
        if scope
        else PRIVATE_ROLE
    )
    core.add("private.role", section("private.role", role))
    core.add("private.persona", scope.persona_prompt if scope else private_persona_prompt(persona))
    if scope is None and persona_scope_needed(persona):
        core.add(
            "private.persona_scope",
            section("private.persona_scope", "\n" + PRIVATE_PERSONA_SCOPE),
        )
    rules = PRIVATE_RULES
    if scope:
        rules = PRIVATE_SHARED_RULES + "只能使用本轮实际提供的工具；没有对应工具时，不要假称已执行。"
    core.add("private.rules", section("private.rules", "\n" + rules))
    if allow_silence:
        core.add(
            "private.turn_taking",
            section("private.turn_taking", "\n" + PRIVATE_TURN_TAKING),
        )
    if computer:
        core.add("private.media", section("private.media", "\n" + PRIVATE_MEDIA))
        core.add(
            "private.toolkits", section("private.toolkits", "\n" + PRIVATE_TOOLKITS)
        )
    if tasks:
        core.add(
            "private.delegation",
            section("private.delegation", "\n" + PRIVATE_DELEGATION),
        )
        core.add("private.team", section("private.team", "\n" + PRIVATE_TEAM))
    if scope is None:
        core.add(
            "private.context_guide",
            section("private.context_guide", "\n" + PRIVATE_CONTEXT_GUIDE),
        )
        core.add("private.rhythm", section("private.rhythm", "\n" + rhythm_style(persona)))
    core.add("private.safety", section("private.safety", "\n" + PRIVATE_SAFETY))
    core_text, core_spans = _stripped(core)

    if isinstance(context, str):
        stable_json, volatile_json = context, ""
    else:
        stable_json, volatile_json = context.render_stable(), context.render_volatile()
    profile = ContentBuilder()
    if stable_json:
        profile.add(
            "private.context_header",
            section("private.context_header", PRIVATE_CONTEXT_HEADER),
        )
        profile.add("private.context", section("private.context", stable_json))
    profile_text, profile_spans = _stripped(profile)

    turn = ContentBuilder()
    if volatile_json:
        turn.add(
            "private.turn_header",
            section("private.turn_header", PRIVATE_TURN_HEADER),
        )
        turn.add("private.turn_context", section("private.turn_context", volatile_json))
    if request.time_note:
        turn.add(
            "private.time_note",
            section("private.time_note", "\n" + request.time_note),
        )
    if tasks and just_finished:
        turn.add(
            "private.just_finished",
            section("private.just_finished", "\n" + PRIVATE_JUST_FINISHED),
        )
    payload = getattr(context, "payload", None)
    payload = payload if isinstance(payload, dict) else {}
    if payload.get("last_reply_cut"):
        # 上一条分条被他打断：没发的不在历史里，告诉模型说到哪了（本轮层，不碰前缀）。
        turn.add(
            "private.reply_cut", section("private.reply_cut", "\n" + PRIVATE_REPLY_CUT)
        )
    if payload.get("recent_rhythm"):
        turn.add(
            "private.rhythm_mix",
            section("private.rhythm_mix", "\n" + PRIVATE_RHYTHM_MIX),
        )
    if payload.get("offer_waiting"):
        # 上次主动问他要不要帮忙、还没表态：说明怎么接（本轮层，不碰前缀）。
        turn.add(
            "private.offer_waiting",
            section("private.offer_waiting", "\n" + PRIVATE_OFFER_WAITING),
        )
    if round_note:
        section_id, note = round_note
        turn.add(section_id, section(section_id, "\n" + note))
    if turn_style:
        turn.add(
            "private.turn_style", section("private.turn_style", "\n" + turn_style)
        )
    turn_text, turn_spans = _stripped(turn)

    window = private_agent_history(
        request.history,
        anchor_user_id=_anchor_user(request) if anchor and scope is None else None,
    )
    history = list(window.messages)
    if not history or history[-1].get("role") != "user":
        history.append({"role": "user", "content": request.user_input})

    messages: list[dict[str, Any]] = []
    spans: list[dict[str, Any]] = []
    for text, parts in ((core_text, core_spans), (profile_text, profile_spans)):
        if text:
            spans.extend(span.as_dict(len(messages)) for span in parts)
            messages.append({"role": "system", "content": text})
    messages.extend(history)
    if turn_text:
        spans.extend(span.as_dict(len(messages)) for span in turn_spans)
        messages.append({"role": "system", "content": turn_text})
    if scope is None:
        remember_manifest(messages, spans)
    if spans_out is not None:
        spans_out.extend(spans)
    if meta_out is not None:
        meta_out.update(
            {
                "layers": {
                    "system": layer_digest(core_text),
                    "profile": layer_digest(profile_text),
                    "history": layer_digest(history[0]) if history else "",
                },
                "history": {
                    "kept": len(history),
                    "dropped": window.dropped,
                    "chars": window.chars,
                    "moved": window.moved,
                    "reason": window.reason,
                },
                "chars": {
                    "system": len(core_text),
                    "profile": len(profile_text),
                    "turn": len(turn_text),
                },
            }
        )
    return messages


def with_call_hint(
    rows: list[dict[str, Any]], tool: str, yes: str, no: str
) -> list[dict[str, Any]]:
    """等他确认的事附上一句怎么调（渐进式披露下这些工具的说明不在工具表里，
    不附的话模型得先展开一次才知道 confirm 怎么写，多绕一轮）。只进本轮资料。"""

    from .tool_catalog import direct_names, disclosure_mode

    if not rows or disclosure_mode() == "full" or tool in direct_names():
        return rows
    hint = (
        f"他同意：use_tool(tool={tool}, args={{action:{yes}, confirm_id}})；"
        f"不同意：action:{no}"
    )
    return [{**row, "how": hint} if isinstance(row, dict) else row for row in rows]


def tool_table(
    *,
    is_superuser: bool,
    computer: bool,
    tasks: bool,
    manage: bool,
) -> tuple[list[dict[str, Any]], frozenset[str]]:
    """这一轮发给模型的工具表（默认渐进式：族目录 + 直达工具）和他能用的全部工具名。

    同一位用户只随可用性（电脑/后台任务/群管/超管）变化，逐字稳定，满足前缀缓存规则。
    """

    from .tool_catalog import request_tools

    tools = available_tools(
        is_superuser=is_superuser, computer=computer, tasks=tasks, manage=manage
    )
    return request_tools(tools), frozenset(tool.name for tool in tools)


def _stable_tools() -> bool:
    return bool(getattr(private_agent_config, "private_agent_stable_tools", True))


def _round_tools(
    tools: list[dict[str, Any]],
    *,
    final: bool = False,
    allowed: frozenset[str] | None = None,
) -> dict[str, Any]:
    """这一轮的 tools/tool_choice。

    开着 ``PRIVATE_AGENT_STABLE_TOOLS`` 时工具表永远是同一份（它是请求前缀的一部分，换了
    整段缓存失效）：最后一轮用 ``tool_choice="none"`` 不许再调；只放行部分工具的轮
    （汇报/协调）靠执行时拦截。关着时退回旧做法：最后一轮不带工具、只放行的轮只带那几个。
    """

    if _stable_tools():
        if final:
            return {"tools": tools, "tool_choice": "none"}
        return {"tools": tools}
    if final:
        return {"tools": []}
    if allowed is not None:
        from .tool_catalog import META_TOOLS

        return {
            "tools": [
                tool
                for tool in tools
                if str((tool.get("function") or {}).get("name")) in allowed | META_TOOLS
            ]
        }
    return {"tools": tools}


def _trace_prompt(
    user_id: int, pipeline: str, meta: dict[str, Any], tools: list[dict[str, Any]]
) -> str | None:
    """记下分层指纹，和上一轮比出第一处变化的层；写进 Trace。返回变化的层名。"""

    from .cache import layer_digest, note_prefix

    layers = dict(meta.get("layers") or {})
    layers["tools"] = layer_digest(tools)
    diff = note_prefix(user_id, pipeline, layers)
    try:
        from ..runtime.execution_trace import trace_event

        trace_event(
            "prompt",
            "私聊提示词分层",
            status="success",
            output={
                "pipeline": pipeline,
                "tool_count": len(tools),
                "tool_chars": len(json.dumps(tools, ensure_ascii=False)),
                "history": meta.get("history"),
                "chars": meta.get("chars"),
                "prefix_changed": diff.get("changed"),
                "stable_layers": diff.get("stable_layers"),
                "first": diff.get("first"),
            },
        )
    except Exception:  # noqa: BLE001
        dbg_exc("私聊提示词分层记录失败(忽略)")
    history = meta.get("history") or {}
    dbg(
        f"私聊用户 {user_id} {pipeline} 提示词: 历史 {history.get('kept')} 条"
        f"（{history.get('reason')}），前缀变化层={diff.get('changed') or '无'}"
    )
    return diff.get("changed")


def _record_usage(
    pipeline: str, result: Any, user_id: int, round_index: int, changed: str | None
) -> None:
    from .cache import record_usage

    try:
        entry = record_usage(
            pipeline,
            result,
            user_id=user_id,
            round_index=round_index,
            changed=changed if round_index == 0 else None,
        )
    except Exception:  # noqa: BLE001
        dbg_exc("私聊缓存统计失败(忽略)")
        return
    if entry.get("hit_rate") is not None:
        dbg(
            f"私聊用户 {user_id} {pipeline} 第 {round_index + 1} 次请求: 缓存命中 "
            f"{entry.get('cached')}/{entry.get('cached', 0) + entry.get('miss', 0)} tokens"
        )


def _anchor_user(request: PrivateTurnRequest | PrivatePromptInput) -> int | None:
    user_id = request.user_id
    if user_id is None:
        return None
    try:
        return int(user_id)
    except (TypeError, ValueError):
        return None


def _stripped(builder: ContentBuilder) -> tuple[str, list[Span]]:
    """拼好一层并去掉首尾空白，分段位置跟着平移、截到文本范围内。"""

    raw, spans = builder.build()
    lead = len(raw) - len(raw.lstrip())
    text = raw.strip()
    moved = []
    for span in spans:
        start = max(span.start - lead, 0)
        end = min(span.end - lead, len(text))
        if end > start:
            moved.append(Span(span.section_id, start, end))
    return text, moved


def split_reply(text: str) -> list[str]:
    """按 ||| 分条，清洗每条；空条丢弃，最多 MAX_PARTS 条（多的并进最后一条）。"""

    parts = [
        normalize_qq_text(part).text.strip()
        for part in str(text or "").split(SPLIT_MARK)
    ]
    parts = [part for part in parts if part]
    if len(parts) > MAX_PARTS:
        parts = [*parts[: MAX_PARTS - 1], "\n".join(parts[MAX_PARTS - 1 :])]
    return parts


def verify_claims(text: str, succeeded: set[str]) -> str:
    verified = set(succeeded)
    for name in succeeded:
        verified.update(_CLAIM_ALIASES.get(name, ()))
    check = check_action_claims(text, frozenset(verified))
    if check.changed:
        dbg(f"私聊回复去掉了没有依据的完成声明: {check.families}")
    return check.text


def _normalized_reply(text: str) -> str:
    import re

    plain = re.sub(r"【[^】]{1,12}】", "", str(text or ""))
    plain = plain.replace(SPLIT_MARK, "")
    return re.sub(r"[\s，。！？!?,.~\uff5e…]+", "", plain)


def repeats_last_reply(text: str, history: list[dict[str, str]]) -> bool:
    """这条回复是不是和他看到的上一条回复几乎一样（复读）。只比较足够长的回复。"""

    from difflib import SequenceMatcher

    current = _normalized_reply(text)
    if len(current) < REPEAT_MIN_CHARS:
        return False
    previous = next(
        (
            str(item.get("content") or "")
            for item in reversed(history)
            if item.get("role") == "assistant"
        ),
        "",
    )
    before = _normalized_reply(previous)
    if len(before) < REPEAT_MIN_CHARS:
        return False
    return SequenceMatcher(None, current, before).ratio() >= REPEAT_SIMILARITY


def compact_payload(value: Any) -> Any:
    """工具结果瘦身：去掉值为 None/空串/空列表/空对象的键（False 和 0 保留，它们有意义）。"""

    if isinstance(value, dict):
        cleaned = {}
        for key, raw in value.items():
            item = compact_payload(raw)
            if item is None or item in ("", [], {}):
                continue
            cleaned[key] = item
        return cleaned
    if isinstance(value, list | tuple):
        return [compact_payload(item) for item in value]
    return value


def tool_content(payload: dict[str, Any], limit: int | None = None) -> str:
    """工具结果转紧凑 JSON（无多余空格、去掉空字段）；太长时截掉尾部并标明，模型知道结果不完整。"""

    if limit is None:
        limit = int(
            getattr(private_agent_config, "private_agent_tool_result_chars", TOOL_RESULT_CHAR_LIMIT)
        )
    content = json.dumps(
        compact_payload(payload), ensure_ascii=False, separators=(",", ":"), default=str
    )
    if len(content) <= limit:
        return content
    omitted = len(content) - limit
    return (
        content[:limit]
        + f"…（结果太长，后面 {omitted} 字省略；需要细节就缩小范围再查，或放到后台做）"
    )


def _assistant_with_calls(message: Any) -> dict[str, Any]:
    calls = []
    for call in getattr(message, "tool_calls", None) or []:
        function = getattr(call, "function", None)
        if function is None:
            continue
        calls.append(
            {
                "id": str(getattr(call, "id", "") or ""),
                "type": "function",
                "function": {
                    "name": str(getattr(function, "name", "") or ""),
                    "arguments": str(getattr(function, "arguments", "") or "{}"),
                },
            }
        )
    payload: dict[str, Any] = {
        "role": "assistant",
        "content": getattr(message, "content", None) or None,
        "tool_calls": calls,
    }
    reasoning = getattr(message, "reasoning_content", None)
    if reasoning:
        payload["reasoning_content"] = reasoning
    from ...llm_openai import assistant_turn

    return assistant_turn(message, payload)


def _parse_args(raw: str) -> Any:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"__invalid__": True}
    return value if isinstance(value, dict) else {"__invalid__": True}


def _call_key(name: str, args: dict[str, Any]) -> str | None:
    """只读调用的去重键；写操作、跑代码、展开目录不去重（每次都可能不同或必须执行）。"""

    from .tool_catalog import OPEN_TOOL, USE_TOOL
    from .tools import WRITE_TOOLS as _WRITES
    from .tools import resolve_alias

    if name == OPEN_TOOL:
        return None
    if name == USE_TOOL:
        name = str(args.get("tool") or "")
        inner = args.get("args")
        args = inner if isinstance(inner, dict) else {}
    name, args = resolve_alias(name, args)
    if not name or name in _WRITES or name == "toolbox":
        # 小工具箱里有掷骰子、抛硬币、随机选：每次都该是新结果，不去重。
        return None
    # 联网也去重：同一轮搜同一个词/打开同一页，第二次不再扣他的次数、不再塞一遍结果。
    return name + json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)


async def _run_tools(
    message: Any, messages: list[dict[str, Any]], ctx: PrivateToolContext
) -> None:
    from .tool_catalog import inner_name, record_call

    assistant = _assistant_with_calls(message)
    deepseek.add_tool_reasoning(assistant, getattr(message, "reasoning_content", None))
    messages.append(assistant)


    async def execute(name: str, raw: str) -> str:
        args = _parse_args(raw)
        key = None if args.get("__invalid__") else _call_key(name, args)
        if args.get("__invalid__"):
            payload: dict[str, Any] = {
                "ok": False,
                "error": "参数不是合法的 JSON 对象",
                "error_code": "invalid_args",
                "hint": "按 schema 重新给出参数",
            }
        elif key is not None and key in ctx.seen_calls:
            # 同一轮里一模一样的只读查询：不再执行、不再把整段结果塞一遍上下文。
            payload = {
                "ok": True,
                "result": "和这一轮前面同样的调用一样，结果见上文",
                "same_as_before": True,
            }
        else:
            payload = await execute_private_tool(name, args, ctx)
            if key is not None and payload.get("ok"):
                ctx.seen_calls.add(key)
            elif key is None:
                # 写操作之后再查，结果可能变了：之前的只读结果作废，照常执行。
                ctx.seen_calls.clear()
        record_call(name, args)
        shown = inner_name(name, args)
        dbg(f"私聊用户 {ctx.user_id} 工具 {shown} ok={payload.get('ok')}")
        return tool_content(payload)

    async for reply in private_tool_replies(assistant["tool_calls"], execute):
        messages.append(dict(reply))  # noqa: PERF401 - retain completed replies on failure
    if ctx.mutated:
        # 写操作立刻落库：后面模型失败、退回纯对话时签到/记忆不能跟着丢。
        await ctx.session.commit()
        ctx.mutated = False


def rhythm_style(persona: dict[str, Any] | None = None) -> str:
    """节奏标签用法（按他人设的表现力/详略）。只随人设变，所以放在开头那层（前缀缓存）。

    私聊用自己的说明（``private_rhythm``）：一条为主、两条其次、三条以上看情绪，
    示例覆盖各种条数和表情包/图片，不再让模型每次都写成三段式。
    """

    from ..prompts.persona import persona_style_levels
    from .rhythm import private_rhythm_instruction

    levels = persona_style_levels(persona) or {}
    return private_rhythm_instruction(
        expressiveness=int(levels.get("expressiveness", 1)),
        verbosity=int(levels.get("verbosity", 1)),
    )


def turn_style(
    user_id: int,
    now: datetime,
    *,
    emoji_pref: str | None = None,
    files: bool = False,
    persona: dict[str, Any] | None = None,
    include_rhythm: bool = False,
) -> str:
    """本轮的发言方式：表情包菜单（额度、冷却每轮都可能变）+ 附件提示。

    节奏说明默认不在这里：它只随人设变，由 ``build_messages`` 放进开头那层
    （``private.rhythm``）；``include_rhythm=True`` 时仍拼在最前（兼容旧调用）。
    """

    from .delivery import private_sticker_instruction

    parts = [rhythm_style(persona)] if include_rhythm else []
    if files:
        parts.append(apply_section("private.files_hint", PRIVATE_FILES_HINT))
    try:
        parts.append(
            private_sticker_instruction(
                user_id, now.date().isoformat(), allow=emoji_pref != "none"
            )
        )
    except Exception:  # noqa: BLE001
        dbg_exc("私聊表情包菜单生成失败(忽略)")
    return "\n".join(part for part in parts if part)


def one_voice(text: str, user_id: int | None = None) -> str:
    """对外只有一个“我”：清掉小助手/子智能体/任务编号这类内部说法（他私聊人设的名字不动）。"""

    from ..prompts.persona import resolve_persona
    from .voice import persona_names, scrub_internal

    try:
        persona = (
            resolve_private_persona(user_id) if user_id else resolve_persona(None)
        )
        names = persona_names(persona)
    except Exception:  # noqa: BLE001
        names = ()
    return scrub_internal(text, persona_names=names)


async def _deliver_text(
    bot: Any,
    user_id: int,
    text: str,
    send: Any,
    now: datetime,
    *,
    pipeline: str = "turn",
    current: Callable[[], bool] | None = None,
    speak: bool = False,
    emotion: object = None,
) -> Delivery:
    """依次发出去；分条期间他发来新消息就停（``PRIVATE_AGENT_INTERRUPT``）。

    返回的 ``delivered`` 只有真正发出去的部分，调用方只把它写进历史。
    """

    from .delivery import deliver, file_uploader
    from .rhythm import InterruptWatch

    text = one_voice(text, user_id)
    return await deliver(
        user_id,
        text,
        send,
        upload_file=file_uploader(bot, user_id) if bot is not None else None,
        today=now.date().isoformat(),
        sleep=asyncio.sleep,
        interrupt=InterruptWatch.start(user_id),
        current=current,
        pipeline=pipeline,
        speak=speak,
        emotion=emotion,
    )


async def _send_parts(
    request: PrivateTurnRequest, text: str, now: datetime, *, speak: bool = False,
    emotion: object = None,
) -> Delivery:
    async def send(message: Any) -> str | None:
        if request.event is None:
            return await send_qq(request.bot, request.user_id, message)
        await request.bot.send(request.event, message)
        return None

    return await _deliver_text(
        request.bot, request.user_id, text, send, now, speak=speak, emotion=emotion,
        current=request.extra.get("opening_current"),
    )


def _is_superuser(user_id: int) -> bool:
    from ...superuser import is_superuser

    return is_superuser(user_id)


async def handle_private_turn(request: PrivateTurnRequest) -> str | None:
    """私聊 Agent 一轮。普通回合返回已送达文本，主动提议只返回草稿。放弃时返回 None。

    整轮绑定这位用户：私聊分段按“本人覆盖 → 全局”解析，真实请求按用户抓取。
    """

    pipeline = next(
        (name for name in OPENING_NOTES if isinstance(request.extra.get(name), dict)),
        "turn",
    )
    use_deepseek = deepseek.config.deepseek_qq_private and request.event is not None and pipeline == "turn"
    with (
        use_private_user(request.user_id, pipeline=pipeline),
        deepseek.qq_turn(enabled=use_deepseek),
    ):
        async with AsyncExitStack() as stack:
            result = await _handle_private_turn(request, pipeline=pipeline, stack=stack)
    if result is not None and pipeline == "turn":
        await schedule_consolidation(request.session, request.user_id, now_beijing())
    return result


async def _handle_private_turn(
    request: PrivateTurnRequest, *, pipeline: str, stack: AsyncExitStack
) -> str | None:
    session = request.session
    user_id = request.user_id
    now = now_beijing()
    resumed = bool(request.extra.get("resumed"))
    opening = pipeline in OPENING_NOTES
    opening_current = request.extra.get("opening_current")
    silence_ok = turn_taking.enabled()
    if not resumed and not opening:
        # 他又说话了：之前“等他说完”的计时器作废，由这一轮接着聊。
        turn_taking.cancel_wait(user_id)
    arrivals_at_start = turn_taking.arrivals(user_id)
    from ...affinity_perks import bonus_limit, load_points

    # 好感等级越高，每天能和 Agent 私聊的轮数越多（基础为 0 = 不限时不变）
    cap = bonus_limit(
        int(private_agent_config.private_agent_daily_turns),
        user_id,
        "private_turns_pct",
        points=await load_points(session, user_id),
    )
    if cap and await turns_today(session, user_id, now) >= cap:
        dbg(f"私聊用户 {user_id} 今日 Agent 轮数已达 {cap}，退回纯对话")
        return None
    try:
        bot_id: int | None = int(request.bot.self_id)
    except (TypeError, ValueError):
        bot_id = None

    deepseek_media = await stack.enter_async_context(
        deepseek_turn.attachments(
            request.bot,
            0,
            request.media if private_agent_config.private_agent_accept_media else [],
            actor_id=user_id,
        )
    )

    from .computer import computer_status, import_media
    from .tasks import tasks_enabled

    computer, computer_reason = await computer_status()
    attachments: list[dict[str, Any]] = []
    if request.media and computer:
        try:
            attachments = await import_media(request.bot, user_id, request.media)
        except Exception:  # noqa: BLE001
            logger.exception(f"私聊用户 {user_id} 附件入箱失败(忽略)")
    unread_files = [
        item
        for index, item in enumerate(request.media or [], start=1)
        if str(item.get("type")) == "file"
        and not any(row.get("id") == f"m{index}" and row.get("ref") for row in attachments)
    ]
    if unread_files:
        # 文件没能进虚拟电脑（电脑没开/离线/入箱失败）：Bot 端直接读文字兜底。
        from . import file_text as private_file_text

        try:
            direct = await private_file_text.read_files(request.bot, request.media)
        except Exception:  # noqa: BLE001
            logger.exception(f"私聊用户 {user_id} 直接读取文件失败(忽略)")
            direct = []
        known = {row.get("id") for row in attachments if row.get("ref")}
        attachments = [row for row in attachments if row.get("id") in known] + [
            {**row, "in_computer": False} for row in direct if row.get("id") not in known
        ]
    if request.media and not any(row.get("ref") for row in attachments):
        # 生产排查用：附件没进电脑时日志里要看得出是电脑没开还是入箱被关。
        logger.warning(
            f"私聊用户 {user_id} 发来 {len(request.media)} 个附件但没有放进虚拟电脑"
            f"（电脑可用={computer}，原因={computer_reason or '入箱关闭或无结果'}）"
        )
    context = await build_private_context(
        session, user_id, bot_id=bot_id, nickname=request.nickname, now=now
    )
    from . import vision as private_vision

    # 之前的图片转述已经写回发图那条历史消息（见 _annotate_turn_message），这里不再放进
    # 资料：放在资料里模型分不清新旧，会把一张旧表情包当成每轮新发的。
    vision = await private_vision.prepare_private_vision(
        request.bot, user_id, request.media
    )
    if request.media:
        # 之后几轮还能 stickers.steal 他刚发的表情包（进程内 10 分钟，只记引用不取字节）。
        from .sticker_tool import remember_media

        remember_media(user_id, request.media)
    if not opening and tasks_enabled():
        from . import team as private_team

        try:
            helper_messages = private_team.unread(user_id, private_team.MAIN)
        except Exception:  # noqa: BLE001
            helper_messages = []
        if helper_messages:
            context.payload["helper_messages"] = helper_messages
    if attachments:
        # 本条消息新发的附件。之前发过的附件写在历史消息里（“已放进他的虚拟电脑：sandbox:…”）。
        context.payload["attachments"] = attachments
        if any(row.get("in_computer") is False for row in attachments):
            context.payload["attachments_note"] = apply_section(
                "private.attachments_unread", PRIVATE_ATTACHMENTS_UNREAD
            )
    elif request.media:
        context.payload["attachments_note"] = apply_section(
            "private.attachments_missing", PRIVATE_ATTACHMENTS_MISSING
        )
    tasks = tasks_enabled()
    from . import store as private_store
    from .voice import dialogue_excerpt, voice_card

    just_finished: list[dict[str, Any]] = []
    if tasks and not opening:
        # 刚做完、还没告诉他的结果：他正好在说话，就顺着这一轮一起说，不另起一条汇报。
        try:
            just_finished = reports.unreported_results(user_id)[:3]
        except Exception:  # noqa: BLE001
            just_finished = []
        if just_finished:
            context.payload["just_finished"] = [
                reports.report_payload(item) for item in just_finished
            ]
    from ..group.agent_bridge import private_view
    from ..group.group_manage import pending_view

    # 群聊 ↔ 私聊协作：从群里转来的事、还在收回复的提问、等他确认的转告（本轮层）。
    try:
        bridge_view = private_view(user_id, now)
        if bridge_view.get("group_relay_waiting"):
            bridge_view["group_relay_waiting"] = with_call_hint(
                bridge_view["group_relay_waiting"], "group_bridge", "confirm", "cancel"
            )
        context.payload.update(bridge_view)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} 读群聊协作状态失败(忽略)")
    manage_waiting = with_call_hint(pending_view(user_id), "group_manage", "confirm", "cancel")
    if manage_waiting:
        # 之前问过他、还在等确认的群管操作：工具结果不进历史，不放这里模型就不知道 confirm_id，
        # 只能重新发起，又得再问一遍（“要发吗？”“发”……循环）。本轮层，不碰前缀。
        context.payload["group_manage_waiting"] = manage_waiting
    from ..schedule.hub import pending_view as schedule_pending_view

    schedule_waiting = with_call_hint(
        schedule_pending_view(user_id), "schedules", "confirm", "drop"
    )
    if schedule_waiting:
        # 等他确认的“给群设定时任务”：同样只进本轮层，免得重新发起又问一遍。
        context.payload["group_schedule_waiting"] = schedule_waiting
    if not opening and not resumed:
        # 上次主动问他要不要帮忙、还没表态：他这句可能就是在回应（本轮层，不碰前缀）。
        from .proactive.feedback import turn_view as _offer_view
        from .proactive.policy import load_settings as _offer_settings

        try:
            offer_settings = _offer_settings()
            if (private_store.load(user_id).get("offers") or {}).get("pending"):
                context.payload.update(
                    private_store.update(user_id, lambda rec: _offer_view(rec, now, offer_settings))
                )
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊用户 {user_id} 读主动提议状态失败(忽略)")
    cut = private_rhythm.cut_note(user_id)
    if cut:
        # 上一条分条被他打断了：只告诉模型发到第几条，没发出去的内容不给（也不在历史里）。
        context.payload["last_reply_cut"] = cut
    mix = private_rhythm.mix_note(user_id, request.history)
    if mix:
        context.payload["recent_rhythm"] = mix
    record = private_store.load(user_id)
    emoji_pref = (record.get("prefs") or {}).get("emoji")
    persona = resolve_private_persona(user_id)
    meta: dict[str, Any] = {}
    messages = build_messages(
        persona,
        context,
        request,
        computer=computer,
        tasks=tasks,
        turn_style=turn_style(
            user_id,
            now,
            emoji_pref=emoji_pref,
            files=bool(tasks and attachments),
            persona=persona,
        ),
        allow_silence=silence_ok,
        just_finished=bool(just_finished),
        round_note=OPENING_NOTES.get(pipeline),
        meta_out=meta,
    )
    if resumed:
        resumed_note = apply_section("private.resumed_note", PRIVATE_RESUMED_NOTE)
        if resumed_note:
            messages.append({"role": "system", "content": resumed_note})
    original_users = {
        index: message["content"]
        for index, message in enumerate(messages)
        if message.get("role") == "user"
    }
    private_vision.attach_to_messages(messages, vision)
    if deepseek_media is not None:
        deepseek_turn.add_to_messages(
            messages, deepseek_media, section="private.deepseek",
            voice_allowed=deepseek.config.deepseek_qq_tts,
        )
    is_superuser = _is_superuser(user_id)
    from ..group.group_manage import refresh_manager_hint

    manage = await refresh_manager_hint(session, user_id)
    tools, available = tool_table(
        is_superuser=is_superuser, computer=computer, tasks=tasks, manage=manage
    )
    changed = _trace_prompt(user_id, pipeline, meta, tools)
    ctx = PrivateToolContext(
        session=session,
        user_id=user_id,
        bot_id=bot_id,
        groups=context.groups,
        # 超级管理员点名时能查 Bot 在的其他群（只给点名单个群的只读工具，不进提示词）
        superuser_groups=(
            await superuser_tool_groups(session, user_id, context.groups)
        )[len(context.groups):]
        if is_superuser
        else [],
        now=now,
        nickname=request.nickname,
        is_superuser=is_superuser,
        bot=request.bot,
        dialogue=dialogue_excerpt(request.history),
        user_input=str(request.user_input or "")[:200],
        voice=voice_card(persona),
        call_them=str((context.payload.get("user") or {}).get("call_them") or ""),
        computer=bool(computer),
        attachment_refs=[str(row["ref"]) for row in attachments if row.get("ref")],
        available=available,
        media=list(request.media or []),
    )
    if pipeline == "scheduled":
        # 定时代办的一轮：不许再设提醒/定时任务（防自我繁殖），不许无人值守地去群里说话或管群。
        from .tools import TOOLS_BY_NAME as _ALL_TOOL_NAMES

        ctx.allowed_tools = frozenset(_ALL_TOOL_NAMES) - WAKE_BLOCKED_TOOLS
    elif pipeline == "offer":
        # 主动提议的一轮只问不做：只放行只读工具（查一查再问），真正动手等他答应了再说。
        from .proactive.decision import OFFER_ALLOWED_TOOLS

        ctx.allowed_tools = OFFER_ALLOWED_TOOLS
    max_rounds = int(private_agent_config.private_agent_max_tool_rounds)
    handoff_after = int(private_agent_config.private_agent_handoff_after)
    nudged = False
    retried = False
    repeat_checked = False

    async def complete_round(round_state: PrivateTurnRound) -> ChatCompletionMessage | None:
        nonlocal nudged, retried, vision
        if opening_current is not None and not opening_current():
            return None
        round_index, final = round_state.index, round_state.final
        # 工具说“已经在等他回话了”（群管待确认）：下一轮直接收尾，不再给工具。
        stop_early = round_state.stopped_early
        if final and round_index > 0:
            handed = pipeline != "offer" and tasks and not stop_early and _auto_handoff(ctx, messages)
            messages.append(
                {
                    "role": "system",
                    "content": apply_section("private.auto_handoff", PRIVATE_AUTO_HANDOFF)
                    if handed
                    else apply_section("private.final_round", PRIVATE_FINAL_ROUND),
                }
            )
        elif (
            tasks
            and pipeline != "offer"
            and not nudged
            and handoff_after
            and not ctx.delegated
            and ctx.heavy_calls >= handoff_after
            and round_index < max_rounds - 1
        ):
            # 自己一路调工具调了好几次还没完：提醒一次交给后台，别让他干等。
            nudged = True
            dbg(f"私聊用户 {user_id} 本轮已调 {ctx.heavy_calls} 次重活工具，提醒放到后台")
            messages.append(
                {
                    "role": "system",
                    "content": apply_section("private.handoff_nudge", PRIVATE_HANDOFF_NUDGE),
                }
            )
        try:
            result = await llm.complete_with_tools_result(
                messages,  # pyright: ignore[reportArgumentType]
                **_round_tools(tools, final=final),
                task="agent_dialogue",
                max_tokens=llm.NO_OUTPUT_LIMIT,
                timeout=COMPLETION_TIMEOUT,
                multimodal=bool(vision.blocks),
                raise_on_unsupported=bool(vision.blocks),
            )
        except llm.LLMMultimodalUnsupportedError:
            # 对话模型拒收图片：改走识图转述，同一轮再请求一次。
            dbg(f"私聊用户 {user_id} 对话模型不收图片，改用识图转述")
            vision = await private_vision.fallback_to_captions(user_id, vision)
            # 重附的旧图挂在更早的历史消息上，也要一起还原。
            for index, content in original_users.items():
                messages[index]["content"] = content
            private_vision.attach_to_messages(messages, vision)
            if deepseek_media is not None:
                deepseek_turn.add_to_messages(
                    messages,
                    deepseek_media,
                    section="private.deepseek",
                    voice_allowed=False,
                    include_hint=False,
                    user_index=max(original_users, default=None),
                )
            result = await llm.complete_with_tools_result(
                messages,  # pyright: ignore[reportArgumentType]
                **_round_tools(tools, final=final),
                task="agent_dialogue",
                max_tokens=llm.NO_OUTPUT_LIMIT,
                timeout=COMPLETION_TIMEOUT,
            )
        if deepseek_turn.drop_rejected_files(
            messages, deepseek_media, llm_retry.error_kind(result), section="private.deepseek"
        ):
            result = await llm.complete_with_tools_result(
                messages,  # pyright: ignore[reportArgumentType]
                **_round_tools(tools, final=final),
                task="agent_dialogue",
                max_tokens=llm.NO_OUTPUT_LIMIT,
                timeout=COMPLETION_TIMEOUT,
                multimodal=bool(vision.blocks),
            )
        _record_usage(pipeline, result, user_id, round_index, changed)
        if not retried and llm_retry.should_retry(result):
            # 上游抖了一下（超时/空回复/限流/服务端错误）：同样的请求再试一次（前缀相同，
            # 基本全命中缓存），而不是直接退回没有人设的纯对话。密钥错、请求非法这类
            # 再试也没用的不试。
            retried = True
            dbg(f"私聊用户 {user_id} 模型无回复（{llm_retry.error_kind(result)}），重试一次")
            await asyncio.sleep(llm_retry.retry_pause(result))
            result = await llm.complete_with_tools_result(
                messages,  # pyright: ignore[reportArgumentType]
                **_round_tools(tools, final=final),
                task="agent_dialogue",
                max_tokens=llm.NO_OUTPUT_LIMIT,
                timeout=COMPLETION_TIMEOUT,
                multimodal=bool(vision.blocks),
            )
            _record_usage(pipeline, result, user_id, round_index, None)
        message = result.message
        if message is None:
            dbg(f"私聊用户 {user_id} 模型无回复（{llm_retry.error_kind(result)}）")
        return message

    async def apply_tools(message: ChatCompletionMessage) -> bool:
        if opening_current is not None and not opening_current():
            return False
        await _run_tools(message, messages, ctx)
        return True

    def should_regenerate(text: str) -> bool:
        nonlocal repeat_checked
        if repeat_checked or not repeats_last_reply(text, request.history):
            return False
        # 和上一条几乎一字不差：提醒一次换个说法。
        repeat_checked = True
        dbg(f"私聊用户 {user_id} 回复和上一条几乎一样，要求换个说法")
        note = apply_section("private.repeat_guard", PRIVATE_REPEAT_GUARD)
        if not note:
            return False
        messages.append({"role": "system", "content": note})
        return True

    text = await run_private_turn_loop(
        max_tool_rounds=max_rounds,
        complete=complete_round,
        run_tools=apply_tools,
        stop_tools=lambda: ctx.stop_tools,
        regenerate=should_regenerate,
    )

    if opening_current is not None and not opening_current():
        return None
    if not resumed and not opening:
        await _annotate_turn_message(
            session,
            user_id,
            [*private_vision.history_notes(vision), *attachment_notes(attachments)],
        )
    wrote = has_write_result(ctx.succeeded)
    text, speak = deepseek_turn.split_voice(text.strip())
    if pipeline == "offer":
        # 只生成草稿。调度器复核候选与授权后才可发送，绝不进入通用附件发送流程。
        return one_voice(verify_claims(text, ctx.succeeded), user_id) if text else None
    silence = turn_taking.parse_silence(text)
    text = silence.text
    if silence.silent and silence_ok and not opening and not wrote:
        if silence.kind == "wait" and not resumed:
            turn_taking.schedule_wait(
                request.bot,
                user_id,
                seconds=float(private_agent_config.private_agent_wait_seconds),
                since=arrivals_at_start,
            )
            dbg(f"私聊用户 {user_id} 本轮不说话：等他说完")
        else:
            dbg(f"私聊用户 {user_id} 本轮不说话：不需要回应")
        _trace_silence(user_id, silence.kind)
        return ""
    if not text.strip():
        if wrote:
            text = "好啦，已经帮你处理好了~"
        else:
            return None
    if (
        silence_ok
        and pipeline != "scheduled"
        and not wrote
        and turn_taking.newer_message_arrived(user_id, arrivals_at_start)
        and turn_taking.may_yield(user_id)
    ):
        # 想好了还没发，他又发来新消息：这条让给下一轮，看到全部消息再一起回。
        turn_taking.record_yield(user_id)
        dbg(f"私聊用户 {user_id} 有新消息排队，本轮回复让给下一轮")
        _trace_silence(user_id, "yield")
        return ""
    turn_taking.record_spoke(user_id)
    text = verify_claims(text, ctx.succeeded)
    if not split_reply(text):
        return None
    # 这一轮要开口了：上一条被打断的记录用过了（这轮自己被打断会重新记）。
    private_rhythm.clear_cut(user_id)
    from ..prompts.persona import persona_style_levels
    from ..speech.rhythm import declared_emotion

    previous = record.get("emotion") or {}
    expression = update_emotion_state(previous, declared_emotion(text), now=now)
    pace = emotion_context_state(
        expression, now=now,
        expressiveness=persona_style_levels(persona).get("expressiveness", 1),
    )
    sent = await _send_parts(
        request, text, now, speak=speak, emotion=pace,
    )
    if sent.delivery_unknown and not sent.delivered:
        return ""
    delivered = sent.delivered
    if not delivered:
        return None
    if just_finished and (sent.skipped or sent.authorization_lost):
        # 结果可能正好在没发出去的那几条里：不标记，下一轮顺着聊天再告诉他。
        dbg(f"私聊用户 {user_id} 顺带告知结果时被打断，结果留到下一轮")
    elif just_finished:
        try:
            reports.mark_reported(user_id, just_finished, via="chat")
        except Exception:  # noqa: BLE001
            dbg_exc(f"私聊用户 {user_id} 标记已顺带告知的结果失败(忽略)")
    if not opening and "my_data.wipe" not in ctx.succeeded:
        # 提议、定时唤醒和群聊转接都不是这位用户刚来找我。
        if expression != previous:
            try:
                private_store.update(user_id, lambda data: data.update(emotion=expression))
            except OSError:
                dbg_exc(f"私聊用户 {user_id} 保存语气失败")
        from ...affinity_perks import acknowledge_levelup

        acknowledge_levelup(user_id, "private", context.payload.get("relationship_today", {}).get("just_leveled_up"))
        await _after_turn(session, user_id, now)
    return "\n".join(delivered)


def _auto_handoff(ctx: PrivateToolContext, messages: list[dict[str, Any]]) -> bool:
    """工具轮次用完还在调工具：把这件事自动放到后台接着做（带上已经查到的）。

    只在开着 ``PRIVATE_AGENT_AUTO_HANDOFF``、本轮没派过、确实调过重活工具时做；
    额度满了或出错就返回 False，照旧走最后一轮硬答。
    """

    if (
        not private_agent_config.private_agent_auto_handoff
        or ctx.delegated
        or ctx.heavy_calls <= 0
        or not ctx.user_input.strip()
    ):
        return False
    from . import tasks as private_tasks
    from .voice import handoff_findings, infer_toolsets, short_title

    findings = handoff_findings(messages)
    brief = (
        apply_section("private.handoff_findings", PRIVATE_HANDOFF_FINDINGS) + "\n" + findings
    )
    if ctx.attachment_refs:
        brief += f"\n他这次发来的文件：{' '.join(ctx.attachment_refs[:6])}"
    goal = f"把他这次要的做完并交付：{ctx.user_input.strip()}"[:600]
    try:
        private_tasks.start_task(
            ctx.bot,
            ctx.user_id,
            title=short_title(ctx.user_input),
            goal=goal,
            brief=brief[:4000],
            toolsets=infer_toolsets(computer=ctx.computer, has_refs=bool(ctx.attachment_refs)),
            save_to_notes=False,
            now=ctx.now,
            dialogue=ctx.dialogue,
            asked=ctx.user_input,
            voice=ctx.voice,
            call_them=ctx.call_them,
            origin="auto_handoff",
        )
    except Exception as exc:  # noqa: BLE001
        dbg(f"私聊用户 {ctx.user_id} 自动放到后台失败，照旧直接回答: {exc}")
        return False
    ctx.delegated += 1
    ctx.succeeded.add("delegate_task")
    dbg(f"私聊用户 {ctx.user_id} 工具轮次用完，已自动放到后台接着做")
    _trace_handoff(ctx.user_id, ctx.heavy_calls)
    return True


def _trace_handoff(user_id: int, heavy_calls: int) -> None:
    try:
        from ..runtime.execution_trace import trace_event

        trace_event(
            "decision",
            "私聊自动放到后台",
            status="success",
            output={"user_id": user_id, "heavy_calls": heavy_calls},
        )
    except Exception:  # noqa: BLE001
        dbg_exc("私聊自动转后台记录失败(忽略)")


def _trace_silence(user_id: int, kind: str) -> None:
    try:
        from ..runtime.execution_trace import trace_event

        trace_event(
            "decision",
            "私聊发言判断",
            status="success",
            output={"user_id": user_id, "silent": kind},
        )
    except Exception:  # noqa: BLE001
        dbg_exc("私聊发言判断记录失败(忽略)")


async def resume_after_wait(bot: Any, user_id: int) -> None:
    """“等他说完”到时间他没再说话：拿回合锁，用最近的聊天记录自己接上话。"""

    from nonebot_plugin_orm import get_session

    from ...private_chat_bridge import auto_paused, user_turn_lock
    from .history import record_outgoing

    bot = bot or _any_bot()
    if bot is None:
        return
    since = turn_taking.arrivals(user_id)

    def current() -> bool:
        return (
            private_agent_config.private_agent_enabled
            and not auto_paused(user_id)
            and not turn_taking.newer_message_arrived(user_id, since)
        )

    async with user_turn_lock(user_id):
        if not current():
            return
        async with get_session() as session:
            history = await _recent_history(session, user_id)
            if not history or history[-1]["role"] != "user":
                return
            request = PrivateTurnRequest(
                bot=bot,
                event=None,
                user_id=user_id,
                user_input=history[-1]["content"],
                raw_text="",
                history=history,
                session=session,
                extra={"resumed": True, "opening_current": current},
            )
            text = await handle_private_turn(request)
        if text:
            await record_outgoing(user_id, text, now_beijing())


async def _after_turn(session: Any, user_id: int, now: datetime) -> None:
    """送达后结算好感和每日任务，不影响已发出的回复。"""

    try:
        await affinity.grant(
            session,
            user_id,
            "private_chat",
            PRIVATE_CHAT_AFFINITY,
            note="私聊聊天",
            now=now,
        )
        from ...affinity_perks import settle_quests

        # 每日任务“私聊聊几轮”做完了就把奖励发掉
        await settle_quests(session, user_id, now=now)
        await session.commit()
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} 好感记录失败(忽略)")
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            dbg_exc("私聊好感回滚失败(忽略)")


# ── 子任务汇报轮与进度 ────────────────────────────────────────────────────

REPORT_HISTORY_MESSAGES = 20


def _any_bot() -> Any:


    bots = [bot for bot in get_bots().values() if bot is not None]
    return bots[0] if bots else None


def attachment_notes(attachments: list[dict[str, Any]]) -> list[str]:
    """本轮附件入箱结果写进历史的一句话：后几轮他说“这个文件”时模型知道它在哪。"""

    notes: list[str] = []
    for row in attachments or []:
        label = {"image": "图片", "file": "文件", "record": "语音", "video": "视频"}.get(
            str(row.get("type")), "附件"
        )
        name = str(row.get("name") or "").strip()
        title = f"{label}「{name[:60]}」" if name else label
        if row.get("ref"):
            size = f"，{row['size']}" if row.get("size") else ""
            notes.append(f"（这条里的{title}已放进他的虚拟电脑：{row['ref']}{size}）")
        elif row.get("text_excerpt"):
            # 没进电脑但读出了文字：节选写进历史，后几轮还能接着用。
            from .file_text import HISTORY_EXCERPT_CHARS, excerpt

            text = excerpt(str(row["text_excerpt"]), HISTORY_EXCERPT_CHARS)
            template = apply_section("private.attachment_excerpt", PRIVATE_ATTACHMENT_EXCERPT)
            if template:
                notes.append(template.replace("{title}", title).replace("{text}", text))
        elif row.get("failed"):
            notes.append(f"（这条里的{title}没能放进虚拟电脑：{row['failed']}）")
    return notes


async def _annotate_turn_message(session: Any, user_id: int, notes: list[str]) -> None:
    """把识图转述、附件位置追加到他这条消息的入库内容上（历史里原位可见）。

    出错只记日志：不能影响这一轮回复。
    """

    notes = [note for note in notes if note]
    if not notes:
        return
    from sqlalchemy import select, update

    from ...data_models.chat_message import ChatMessage

    try:
        session_id = await latest_session_id(session, user_id)
        if session_id is None:
            return
        row = (
            await session.execute(
                select(ChatMessage.id, ChatMessage.content)
                .where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.role == "user",
                    ChatMessage.is_deleted.is_(False),
                )
                .order_by(ChatMessage.id.desc())
                .limit(1)
            )
        ).first()
        if row is None:
            return
        message_id, content = row
        content = str(content or "")
        extra = [note for note in notes if note not in content]
        if not extra:
            return
        await session.execute(
            update(ChatMessage)
            .where(ChatMessage.id == message_id)
            .values(content="\n".join([content, *extra]).strip())
        )
        await session.commit()
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} 写回识图/附件说明失败(忽略)")
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            dbg_exc("私聊写回说明回滚失败(忽略)")


async def _recent_history(session: Any, user_id: int) -> list[dict[str, str]]:
    from sqlalchemy import select

    from ...data_models.chat_message import ChatMessage

    session_id = await latest_session_id(session, user_id)
    if session_id is None:
        return []
    rows = (
        await session.execute(
            select(ChatMessage.role, ChatMessage.content)
            .where(ChatMessage.session_id == session_id, ChatMessage.is_deleted.is_(False))
            .order_by(ChatMessage.id.desc())
            .limit(
                int(
                    getattr(
                        private_agent_config,
                        "private_agent_history_messages",
                        REPORT_HISTORY_MESSAGES,
                    )
                )
            )
        )
    ).all()
    return [
        {"role": str(role), "content": str(content or "")}
        for role, content in reversed(rows)
        if role in {"user", "assistant"}
    ]


REPORT_MAX_ROUNDS = 2
COORDINATE_MAX_ROUNDS = 3


def _report_tools(user_id: int, computer: bool) -> list[dict[str, Any]]:  # noqa: FBT001
    """汇报/协调轮的工具表：和主回合同一份（只放行 tasks，执行时拦截），保住前缀缓存。

    关着 ``PRIVATE_AGENT_STABLE_TOOLS`` 时只给 tasks 一个（旧做法）。
    """

    from .tools import TOOLS_BY_NAME

    if not _stable_tools():
        return [TOOLS_BY_NAME["tasks"].schema()]
    from ..group.group_manage import manager_hint
    from .tasks import tasks_enabled

    return tool_table(
        is_superuser=_is_superuser(user_id),
        computer=computer,
        tasks=tasks_enabled(),
        manage=manager_hint(user_id),
    )[0]


async def _task_reply(
    bot: Any,
    user_id: int,
    now: datetime,
    *,
    pipeline: str,
    payload: dict[str, Any],
    rounds: int,
    current: Callable[[], bool],
) -> tuple[str, set[str]]:
    """汇报和团队协调共用后台模型入口。只有等待回答或协调任务时能调 tasks。"""
    from nonebot_plugin_orm import get_session

    from .computer import computer_ready

    if pipeline == "report":
        notice = apply_section("private.report_notice", PRIVATE_REPORT_NOTICE)
        note = ("private.report_turn", PRIVATE_REPORT_TURN)
    else:
        notice = apply_section("private.coordinate_notice", PRIVATE_COORDINATE_NOTICE)
        note = ("private.coordinate_turn", PRIVATE_COORDINATE_TURN)
    notice += "\n" + json.dumps(payload, ensure_ascii=False)
    async with get_session() as session:
        history = await _recent_history(session, user_id)
        context = await build_private_context(session, user_id, bot_id=None, nickname=None, now=now)
        request = PrivateTurnRequest(
            bot=bot, event=None, user_id=user_id, user_input=notice, raw_text="",
            history=[*history, {"role": "user", "content": notice}], session=session,
        )
        persona = resolve_private_persona(user_id)
        computer = computer_ready()
        meta: dict[str, Any] = {}
        messages = build_messages(
            persona, context, request, computer=computer, tasks=True,
            turn_style=turn_style(user_id, now, persona=persona),
            allow_silence=turn_taking.enabled(), round_note=note, meta_out=meta,
        )
        ctx = PrivateToolContext(
            session=session, user_id=user_id, bot_id=None, groups=context.groups,
            now=now, bot=bot,
            allowed_tools=frozenset({"tasks"}) if rounds else frozenset(),
        )
        tools = _report_tools(user_id, computer)
        changed = _trace_prompt(user_id, pipeline, meta, tools)
        for index in range(rounds + 1):
            if not current():
                break
            final = index == rounds
            kwargs = _round_tools(tools, final=final, allowed=ctx.allowed_tools)
            result = await llm_retry.complete_with_retry(
                lambda options=kwargs: llm.complete_with_tools_result(
                    messages,  # pyright: ignore[reportArgumentType]
                    **options,
                    task="agent_dialogue",
                    max_tokens=llm.NO_OUTPUT_LIMIT,
                    timeout=COMPLETION_TIMEOUT,
                    priority="background",
                )
            )
            _record_usage(pipeline, result, user_id, index, changed)
            message = result.message
            if message is None:
                break
            if getattr(message, "tool_calls", None) and not final:
                if not current():
                    break
                await _run_tools(message, messages, ctx)
                continue
            return str(getattr(message, "content", "") or ""), ctx.succeeded
        return "", ctx.succeeded


async def _send_task_update(
    bot: Any, user_id: int, text: str, now: datetime,
    *, pipeline: str, current: Callable[[], bool],
) -> bool:
    """汇报和协调只保存已确认发出的部分，未说完的结果留给下一次对话。"""
    from .history import record_outgoing

    sent = await _deliver_text(
        bot, user_id, text, partial(send_qq, bot, user_id), now,
        pipeline=pipeline, current=current,
    )
    if not sent.delivered:
        return False
    try:
        await record_outgoing(user_id, sent.text, now)
    except Exception:  # noqa: BLE001
        dbg_exc(f"私聊用户 {user_id} {pipeline} 已发出但入库失败")
    return not (sent.skipped or sent.authorization_lost or sent.delivery_unknown)


async def report_task(bot: Any, user_id: int, task: dict[str, Any]) -> bool:
    """在对话锁内复核结果。聊天里已有答案时直接交还任务，不重复追问。"""
    from ...private_chat_bridge import user_turn_lock

    bot = bot or _any_bot()
    if bot is None:
        return False
    with use_private_user(user_id, pipeline="report"):
        async with user_turn_lock(user_id):
            pending = reports.current_payload(user_id, task)
            if pending is None:
                return task.get("reported_state") == task.get("status")

            def current() -> bool:
                return reports.current_payload(user_id, pending) == pending

            now = now_beijing()
            blocked = pending.get("status") == "blocked" and not pending.get("batch")
            try:
                text, succeeded = await _task_reply(
                    bot, user_id, now, pipeline="report", payload=reports.report_payload(pending),
                    rounds=REPORT_MAX_ROUNDS if blocked else 0, current=current,
                )
            except Exception:  # noqa: BLE001
                dbg_exc(f"私聊用户 {user_id} 汇报轮出错，改用模板")
                text, succeeded = "", set()
            silence = turn_taking.parse_silence(text)
            if (silence.silent or not text.strip()) and succeeded & {"tasks.answer", "tasks.message"}:
                return True
            if not current():
                return False
            text = silence.text if not silence.silent else ""
            if not text.strip():
                text = reports.fallback_report(pending)
            if any(item.get("status") != "done" for item in [pending, *pending.get("batch", [])]):
                text = verify_claims(text, set())
            return await _send_task_update(bot, user_id, text, now, pipeline="report", current=current)


async def coordinate(bot: Any, user_id: int) -> None:
    """有未读的协作问题时先尝试内部回答，必要时才联系用户。"""
    from ...private_chat_bridge import user_turn_lock
    from . import store as private_store
    from . import team as private_team

    bot = bot or _any_bot()
    if bot is None:
        return

    with use_private_user(user_id, pipeline="coordinate"):
        async with user_turn_lock(user_id):
            record = private_store.load(user_id)
            incoming = private_team.questions(record)
            now = now_beijing()
            if not incoming or reports.quiet(record, now):
                return

            def current() -> bool:
                fresh = private_store.load(user_id)
                return not reports.quiet(fresh, now_beijing()) and (
                    incoming.keys() <= private_team.questions(fresh).keys()
                )

            text, succeeded = await _task_reply(
                bot, user_id, now, pipeline="coordinate",
                payload={"helper_messages": list(incoming.values())},
                rounds=COORDINATE_MAX_ROUNDS, current=current,
            )
            silence = turn_taking.parse_silence(text)
            if not silence.silent and silence.text.strip() and current():
                await _send_task_update(
                    bot, user_id, verify_claims(silence.text, succeeded), now,
                    pipeline="coordinate", current=current,
                )
            # 等待期间切到免打扰就保留原问题，已给成员答复的则不重复执行。
            if current() or succeeded & {"tasks.answer", "tasks.message"}:
                private_team.acknowledge_questions(user_id, set(incoming))


async def notify_progress(bot: Any, user_id: int, text: str) -> bool:
    """子任务每完成一步的进度消息：模板文字，直接发，不过模型、不进会话历史。"""

    bot = bot or _any_bot()
    if bot is None:
        return False
    text = one_voice(text, user_id)
    if not text.strip():
        return False
    return await send_qq(bot, user_id, text) == "sent"


__all__ = [
    "MAX_PARTS",
    "SPLIT_MARK",
    "build_messages",
    "coordinate",
    "handle_private_turn",
    "notify_progress",
    "one_voice",
    "report_task",
    "resume_after_wait",
    "split_reply",
    "turns_today",
    "verify_claims",
]
