"""私聊 Agent 的桥：核心 ``ai_chat`` 与可选子插件 ``yawn_agent`` 之间的唯一接口。

核心不 import Agent。Agent 子插件加载时调用 :func:`register_private_handler`
登记处理函数；``ai_chat`` 每轮私聊先问这里有没有处理函数、是否开着，有就交给
Agent，Agent 返回 None（没配模型、出错、超额）时再退回原来的流式对话，私聊
永远有回应。

这里还放私聊 Agent 的配置和“自动接管”的成员选择（``/退出`` 后不再自动接，
``/对话`` 恢复），选择落在 JSON 文件里，重启不丢。
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass, field
from datetime import datetime  # noqa: TC003
from pathlib import Path
from typing import Any, Literal, Optional
from weakref import WeakValueDictionary

from nonebot import get_plugin_config, logger
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from .data_models.agent_memory import AgentMemory
from .data_models.chat_message import ChatMessage
from .data_models.chat_session import ChatSession

# 私聊记忆在 AgentMemory 里的标记：不挂群、scope=private，永远不进群聊提示词。
PRIVATE_MEMORY_SCOPE = "private"
PRIVATE_MEMORY_TYPE = "private_fact"
# 私聊记忆的类别名（给模型和 WebUI 看的中文）。
PRIVATE_MEMORY_LABELS: dict[str, str] = {
    "display_name": "昵称",
    "preferred_address": "希望的称呼",
    "hobby": "爱好",
    "preference": "喜好",
    "dislike": "讨厌的",
    "skill": "擅长",
    "current_status": "近期状态",
}


class PrivateAgentConfig(BaseModel):
    """私聊 Agent 配置，字段从 .env / 环境变量读取。"""

    # 私聊交给 Agent（人设、工具、跨群关系）；关闭后退回原来的纯对话
    private_agent_enabled: bool = True
    # 好友私聊不用先发 /对话，直接由 Agent 回复
    private_agent_auto_reply: bool = True
    # 自动接管只对好友生效；临时会话（群里点头像发起的）仍需 /对话
    private_agent_friends_only: bool = True
    # 每人每天最多多少轮私聊 Agent（0 表示不限），超出后退回纯对话
    private_agent_daily_turns: int = Field(default=120, ge=0, le=10000)
    # 每轮最多调用几轮工具（大活交给小助手，主智能体也能多走几步）
    private_agent_max_tool_rounds: int = Field(default=8, ge=1, le=20)
    # 私聊里每人每天最多联网搜索/读网页几次（0 关闭）；
    # 仍受 WebUI 网页搜索总开关与全站预算约束
    private_agent_web_daily: int = Field(default=10, ge=0, le=200)
    # 允许私聊 Agent 主动发消息（用户设的提醒、早安、签到提醒、生日、倒数日当天）
    private_agent_proactive: bool = True
    # 主动提议：每隔几小时找找能帮他做的事并私聊问他（细节在 WebUI 改）
    private_agent_offers: bool = True
    # 连发合并：对话队列里攒着的连续几条消息（等这么多毫秒）合成一轮回复；0 关闭
    private_agent_merge_window_ms: int = Field(default=1500, ge=0, le=10000)
    # 发言判断：Agent 可以选择这轮不说话（他话没说完 / 不需要回），想回复时
    # 他又发了新消息就把这条让给下一轮一起回，避免连发几条就刷屏。
    private_agent_turn_taking: bool = True
    # 选择“等他说完”后最多等几秒；这期间他没再发消息就自己接上话。
    private_agent_wait_seconds: int = Field(default=25, ge=5, le=600)
    # 私聊里收图片/文件/语音：交给 Agent（可放进他的虚拟电脑），关闭后仍只收文字
    private_agent_accept_media: bool = True
    # 主从多智能体：主 Agent 可以把耗时任务派给隔离上下文的子智能体在后台做
    private_agent_tasks_enabled: bool = True
    # 每人同时最多几个子任务在跑（排队的不算）
    private_agent_task_per_user: int = Field(default=6, ge=1, le=50)
    # 全站同时最多几个子任务在跑；其余排队
    private_agent_task_slots: int = Field(default=30, ge=1, le=200)
    # 每人每天最多派几个子任务（0 表示不限）
    private_agent_task_daily: int = Field(default=90, ge=0, le=5000)
    # 每个子任务最多调用几轮工具
    private_agent_task_max_rounds: int = Field(default=30, ge=2, le=100)
    # 子任务轮次用完还没交付时最多再续几段（每段同样多轮，仍受总时限约束）
    private_agent_task_continuations: int = Field(default=2, ge=0, le=10)
    # 每个子任务最长运行多少秒（不含排队），超时按失败汇报
    private_agent_task_timeout_seconds: int = Field(default=1800, ge=30, le=7200)
    # 后台进度消息的样子：natural 像本人随口报一声（默认）；
    # template 是旧的「标题」 n/m：… 模板
    private_agent_progress_style: Literal["natural", "template"] = "natural"
    # 同一个人两条进度消息至少隔几秒（太近的只记录不发；派活那句回复也算一条）；0 不限
    private_agent_progress_min_gap_seconds: int = Field(default=10, ge=0, le=600)
    # 主 Agent 一轮里自己调了这么多次重活工具（联网/读网页/跑代码/能力包）还没答完，
    # 就提醒它放到后台接着做；0 不提醒
    private_agent_handoff_after: int = Field(default=3, ge=0, le=20)
    # 主 Agent 工具轮次用完还在调工具时，自动把这件事放到后台接着做
    # （而不是用半截结果硬答）
    private_agent_auto_handoff: bool = True
    # 几件后台的事前后脚做完时，等这么多秒合成一次汇报；0 不等
    private_agent_report_batch_seconds: float = Field(default=2.0, ge=0, le=60)
    # ── 上下文与前缀缓存 ──
    # 私聊历史最多带多少字符（从新往旧装）。窗口起点“锚定”：没超预算就不往后挪，
    # 超了一次挪掉一大块，让历史前缀连续很多轮保持不变，提高服务商的前缀缓存命中
    private_agent_history_chars: int = Field(default=9000, ge=1000, le=60000)
    # 交给私聊 Agent 的历史最多读多少条（纯对话兜底仍按原来的 20 条）
    private_agent_history_messages: int = Field(default=40, ge=4, le=200)
    # 窗口要挪时，一次至少挪掉预算的这个比例（0.2 到 0.8），越大缓存越稳、可见历史越短
    private_agent_history_drop_ratio: float = Field(default=0.4, ge=0.2, le=0.8)
    # 早先的单条历史消息超过这么多字时只留头尾（最后一条永远完整）
    private_agent_history_message_chars: int = Field(default=1500, ge=200, le=20000)
    # 最后一轮/汇报轮/协调轮仍发送同一份工具表、用 tool_choice 限制，而不是换工具表
    # （换工具表会让整段前缀缓存失效）；端点不支持 tool_choice 时关掉
    private_agent_stable_tools: bool = True
    # 工具渐进式披露：progressive 每轮只发工具族目录 + 少数直达工具，
    # 其余用 open_tools 展开、use_tool 调用（省掉每轮近三万字的工具 schema）；
    # full 退回每轮发全部工具的完整 schema
    private_agent_tool_disclosure: Literal["progressive", "full"] = "progressive"
    # 单个工具结果进上下文的字符上限（超出截尾并注明）；长网页、长列表别整段塞进上下文
    private_agent_tool_result_chars: int = Field(default=8000, ge=2000, le=40000)
    # 渐进式披露时仍直接放在工具表里的工具（逗号分隔；留空就全部走目录）
    private_agent_direct_tools: str = "delegate_task,tasks,run_code,web_search,recall"
    # 把群里的记忆带进私聊：共同认识的人、各群最近发生的事、他最近在群里说的话
    private_agent_group_memory: bool = True
    # 他最近在群里说的话最多带几句、看多久以内（小时）
    private_agent_group_lines: int = Field(default=4, ge=0, le=20)
    private_agent_group_lines_hours: int = Field(default=24, ge=1, le=168)
    # 私聊记忆整理时顺便写一段“之前聊到哪”的回顾，窗口外的旧话题也接得上
    private_agent_recap: bool = True
    # ── 分条发送 ──
    # 分条逐条发的时候他又发来新消息：剩下没发的文字和表情包就不发了，
    # 没发的部分不进历史，下一轮告诉模型上一条说到哪了
    private_agent_interrupt: bool = True
    # 被打断后，虚拟电脑里的图片/文件（他要的东西）仍然照发
    private_agent_interrupt_keep_media: bool = True
    # 私聊“分条”最多几条（1 到 4；连发、蹦字另算）。群聊仍用 AGENT_REPLY_MAX_PARTS
    private_agent_reply_max_parts: int = Field(default=4, ge=1, le=4)
    # 最近几次回复条数一模一样（如连着三次三条）或每次都分条时，在本轮资料里提醒一句
    private_agent_rhythm_mix_hint: bool = True
    # ── 群管代办（yawn_agent/adapters/qq/group_manage.py）──
    # 群主/管理员（Bot 也是群主/管理员时）可以私聊 Bot 或在网页上
    # 让 Bot 代为禁言、发公告、设群待办等
    group_manage_enabled: bool = True
    # 群管理员登录网页后可以改自己管理的群的 Agent 配置和群人设、在网页上做群管理
    group_manage_webui: bool = True
    # 每人每天最多代办几次写操作（0 表示不限）
    group_manage_daily: int = Field(default=60, ge=0, le=1000)
    # 群策略里“一次最多禁言多久”的硬上限（分钟，QQ 最长 30 天）
    group_manage_max_mute_minutes: int = Field(default=43200, ge=1, le=43200)
    # 私聊里待确认的操作多久没确认就作废（秒）
    group_manage_confirm_seconds: int = Field(default=300, ge=30, le=3600)
    # 不允许通过 Bot 禁言/踢出/改名片 Bot 的超级管理员
    group_manage_protect_superusers: bool = True
    # 群策略与操作记录目录（每群一个 JSON），留空用 data/group_manage
    group_manage_data_dir: str = ""
    # ── 超级管理员全权（yawn_core/superuser.py）──
    # 超级管理员（SUPERUSERS）不必是群主/管理员，也能用群命令、私聊代办群管理、
    # 网页管群 Agent/人设、私聊转告到群等全部能力；Bot 自己仍需是管理员才能执行平台操作
    superuser_full_access: bool = True
    # 超级管理员不计群管代办、私聊转告的每日/每小时额度
    superuser_skip_daily_limits: bool = True
    # 超级管理员不受群主设的代办/转告策略限制
    # （群里关掉了代办、禁用某操作、仅群主可用、关掉转告）
    superuser_bypass_group_policy: bool = True
    # ── 群聊 ↔ 私聊协作（yawn_agent/adapters/qq/agent_bridge.py）──
    # 群里答应“私聊说”的事私聊接着办；私聊里替他在群里转告/提问并把回复转回来；
    # 群里给他的私聊小助手记提醒/待办
    agent_bridge_enabled: bool = True
    # 每人每天最多从群里转到私聊几次（0 表示不限）
    agent_bridge_handoff_daily: int = Field(default=10, ge=0, le=200)
    # 群里说完“私聊你”后等几秒再私聊开口（让群里那句先发出去）
    agent_bridge_handoff_delay_seconds: float = Field(default=3.0, ge=0, le=60)
    # 每人每天最多让我在群里转告/提问几次（0 表示不限）
    agent_bridge_relay_daily: int = Field(default=10, ge=0, le=200)
    # 每个群每小时最多替私聊转告几条（防刷屏；0 表示不限）
    agent_bridge_relay_group_hourly: int = Field(default=6, ge=0, le=100)
    # 群里提问后收回复的时长（小时）
    agent_bridge_ask_hours: int = Field(default=6, ge=1, le=48)
    # 一次提问最多转回几条回复
    agent_bridge_reply_limit: int = Field(default=20, ge=1, le=100)
    # 群里的回复攒这么多秒合成一条私聊转给他；0 收到就转
    agent_bridge_reply_batch_seconds: float = Field(default=20.0, ge=0, le=600)
    # 转告/提问发到群里之前要他确认（他发来下一条消息后才能确认）
    agent_bridge_confirm: bool = True
    # ── 群聊记忆 ↔ 私聊记忆打通（yawn_agent/memory/link.py）──
    # 总开关：忘掉的事两边都不再提/记回来、可静音某个群、私聊里查得到流动记录
    memory_link_enabled: bool = True
    # 他明确允许时，某些类别的私聊事实（称呼、爱好……）群里的我也知道；
    # 关掉时他的设置保留但暂不生效
    memory_link_share: bool = True
    # 他让我忘掉的事，多少天内自动整理不会再记回来
    memory_link_tombstone_days: int = Field(default=180, ge=1, le=3650)
    # 群里每位相关成员最多带几条他允许共享的私聊事实
    memory_link_group_facts: int = Field(default=4, ge=0, le=7)
    # 他在群里亲口让我记住的关于自己的事，私聊里也记着（单向：群 → 私聊）
    memory_link_group_self_facts: bool = True


private_agent_config = get_plugin_config(PrivateAgentConfig)


@dataclass(slots=True)
class PrivateTurnRequest:
    """交给私聊 Agent 的一轮。``history`` 是已入库的近期对话（含本条），不含 system。"""

    bot: Any
    event: Any
    user_id: int
    user_input: str
    raw_text: str
    history: list[dict[str, str]]
    session: Any
    time_note: str = ""
    nickname: Optional[str] = None
    extra: dict[str, Any] = field(default_factory=dict)
    # 本轮（含连发合并进来的）消息里的图片/文件/语音/视频段：{"type", **data}
    media: list[dict[str, Any]] = field(default_factory=list)


# 返回实际送达的文本；None 表示没处理，调用方退回纯对话。
PrivateHandler = Callable[[PrivateTurnRequest], Awaitable[Optional[str]]]

_handler: PrivateHandler | None = None


def register_private_handler(handler: PrivateHandler | None) -> None:
    """Agent 子插件登记（或传 None 注销）私聊处理函数。"""

    global _handler  # noqa: PLW0603
    _handler = handler
    if handler is not None:
        logger.info("私聊 Agent 已接入 Yawn对话")


def get_private_handler() -> PrivateHandler | None:
    """开着且有处理函数时返回它。"""

    if not private_agent_config.private_agent_enabled:
        return None
    return _handler


def auto_reply_available() -> bool:
    return (
        private_agent_config.private_agent_enabled
        and private_agent_config.private_agent_auto_reply
        and _handler is not None
    )


# ── 私聊媒体 ─────────────────────────────────────────────────

PRIVATE_MEDIA_TYPES = ("image", "file", "record", "video")
_MEDIA_LABELS = {"image": "图片", "file": "文件", "record": "语音", "video": "视频"}
MAX_MEDIA_PER_TURN = 8


def event_media(event: Any) -> list[dict[str, Any]]:
    """事件里的图片/文件/语音/视频段（``{"type": ..., **data}``）；没有返回空列表。"""

    try:
        message = event.get_message()
    except Exception:  # noqa: BLE001
        return []
    media: list[dict[str, Any]] = []
    for segment in message:
        kind = str(getattr(segment, "type", "") or "")
        if kind not in PRIVATE_MEDIA_TYPES:
            continue
        data = dict(getattr(segment, "data", None) or {})
        media.append({**data, "type": kind})
        if len(media) >= MAX_MEDIA_PER_TURN:
            break
    return media


def media_accepted() -> bool:
    """私聊 Agent 开着、有处理函数且允许收媒体。"""

    return (
        private_agent_config.private_agent_enabled
        and private_agent_config.private_agent_accept_media
        and _handler is not None
    )


def is_sticker_media(item: dict[str, Any]) -> bool:
    """NapCat 用 sub_type=1 标记表情包图片（与 message_parser._is_sticker 一致）。"""

    if str(item.get("type") or "") != "image":
        return False
    sub_type = item.get("sub_type")
    if sub_type is None:
        sub_type = item.get("subType")
    return str(sub_type or "") == "1"


def describe_media(media: list[dict[str, Any]]) -> str:
    """给历史和模型看的占位：[图片] [表情包] [文件: 报表.xlsx]。"""

    labels = []
    for item in media:
        if is_sticker_media(item):
            labels.append("[表情包]")
            continue
        label = _MEDIA_LABELS.get(str(item.get("type")), "附件")
        name = str(item.get("name") or "") if item.get("type") == "file" else ""
        labels.append(f"[{label}: {name[:40]}]" if name else f"[{label}]")
    return " ".join(labels)


# ── 每位用户的回合锁 ─────────────────────────────────────────
# 对话 worker 的一轮和子任务完成后的汇报轮都要持有它，保证同一个人的私聊里
# 不会两轮交错发消息、交错写会话。

class _PrivateTurnLock(asyncio.Lock):
    def __init__(self) -> None:
        super().__init__()
        self._pending = 0

    def busy(self) -> bool:
        """Include the handoff between releasing and the first waiter waking."""
        return self.locked() or self._pending > 0

    async def acquire(self) -> Literal[True]:
        self._pending += 1
        try:
            return await super().acquire()
        finally:
            self._pending -= 1


_turn_locks: WeakValueDictionary[Hashable, _PrivateTurnLock] = WeakValueDictionary()


def user_turn_lock(user_id: int) -> asyncio.Lock:
    return private_turn_lock(int(user_id))


def private_turn_lock(identity: Hashable) -> _PrivateTurnLock:
    """Serialize a fully qualified private conversation for any adapter."""
    lock = _turn_locks.get(identity)
    if lock is None:
        lock = _PrivateTurnLock()
        _turn_locks[identity] = lock
    return lock


# ── 成员对自动接管的选择 ─────────────────────────────────────

_PREF_LOCK = threading.Lock()
_paused_cache: set[int] | None = None


def _prefs_path() -> Path:
    raw = os.environ.get("PRIVATE_AGENT_STATE_PATH", "").strip()
    return Path(raw) if raw else Path("data") / "private_agent" / "state.json"


def _load_paused() -> set[int]:
    global _paused_cache  # noqa: PLW0603
    if _paused_cache is not None:
        return _paused_cache
    path = _prefs_path()
    paused: set[int] = set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        paused = {
            int(item) for item in raw.get("auto_paused", []) if str(item).isdigit()
        }
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001
        logger.warning(f"私聊 Agent 状态文件损坏，按默认处理: {path}")
    _paused_cache = paused
    return paused


def _save_paused(paused: set[int]) -> None:
    path = _prefs_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"auto_paused": sorted(paused)}, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        logger.warning(f"私聊 Agent 状态写入失败: {path}")


def auto_paused(user_id: int) -> bool:
    with _PREF_LOCK:
        return int(user_id) in _load_paused()


def auto_paused_user_ids() -> frozenset[int]:
    """当前暂停了自动回复的用户（WebUI 状态条计数用）。"""

    return frozenset(_load_paused())


def set_auto_paused(user_id: int, *, paused: bool) -> bool:
    """记录成员是否暂停自动接管；返回状态是否有变化。"""

    with _PREF_LOCK:
        current = set(_load_paused())
        before = int(user_id) in current
        if paused:
            current.add(int(user_id))
        else:
            current.discard(int(user_id))
        if before == paused:
            return False
        global _paused_cache  # noqa: PLW0603
        _paused_cache = current
        _save_paused(current)
        return True


# ── 存储查询（Agent 与 WebUI 共用，核心不依赖子插件） ─────────


async def turns_today(session: Any, user_id: int, now: datetime) -> int:
    """今天 Bot 在私聊里回了这个人几次（assistant 消息数）。"""

    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(
        await session.scalar(
            select(func.count())
            .select_from(ChatMessage)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(
                ChatSession.user_id == user_id,
                ChatSession.group_id.is_(None),
                ChatMessage.role == "assistant",
                ChatMessage.created_at >= start,
            )
        )
        or 0
    )


def private_messages_query(user_id: int) -> Any:
    return (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.session_id)
        .where(
            ChatSession.user_id == user_id,
            ChatSession.group_id.is_(None),
            ChatSession.is_deleted.is_(False),
            ChatMessage.is_deleted.is_(False),
        )
    )


def private_memory_query(
    user_id: int, *, memory_scope: str = PRIVATE_MEMORY_SCOPE
) -> Any:
    return select(AgentMemory).where(
        AgentMemory.scope == memory_scope,
        AgentMemory.group_id.is_(None),
        AgentMemory.subject_user_id == user_id,
        AgentMemory.memory_type == PRIVATE_MEMORY_TYPE,
    )


async def delete_private_memories(
    session: Any, user_id: int, *, key: str | None = None
) -> int:
    """删某人的私聊记忆（可只删一个类别）。不提交。"""

    stmt = delete(AgentMemory).where(
        AgentMemory.scope == PRIVATE_MEMORY_SCOPE,
        AgentMemory.group_id.is_(None),
        AgentMemory.subject_user_id == user_id,
    )
    if key:
        stmt = stmt.where(AgentMemory.memory_key == key)
    result = await session.execute(stmt)
    return int(getattr(result, "rowcount", 0) or 0)


def reset_state_for_tests() -> None:
    global _handler, _paused_cache  # noqa: PLW0603
    _handler = None
    _paused_cache = None


__all__ = [
    "MAX_MEDIA_PER_TURN",
    "PRIVATE_MEDIA_TYPES",
    "PRIVATE_MEMORY_LABELS",
    "PRIVATE_MEMORY_SCOPE",
    "PRIVATE_MEMORY_TYPE",
    "PrivateAgentConfig",
    "PrivateHandler",
    "PrivateTurnRequest",
    "auto_paused",
    "auto_reply_available",
    "delete_private_memories",
    "describe_media",
    "event_media",
    "get_private_handler",
    "is_sticker_media",
    "media_accepted",
    "private_agent_config",
    "private_memory_query",
    "private_messages_query",
    "private_turn_lock",
    "register_private_handler",
    "reset_state_for_tests",
    "set_auto_paused",
    "user_turn_lock",
]
