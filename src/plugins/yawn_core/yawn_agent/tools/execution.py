# ruff: noqa: TID252
"""Agent Tool 的回合级执行上下文与内部结果元数据。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from .args import ToolCallLedger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from src.plugins.yawn_core.data_models.agent_memory import AgentMemory

    from ..group.capabilities import BotGroupCapabilities


@dataclass(frozen=True, slots=True)
class NativeToolBinding:
    """One original registry entry implemented for an authenticated transport."""

    available: Callable[[], Awaitable[bool]]
    execute: Callable[
        [dict[str, Any], ToolExecutionContext], Awaitable[ToolHandlerResult]
    ]
    actions: frozenset[str] = frozenset()
    options: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    propose_only: bool = False
    fields: frozenset[str] | None = None
    property_overrides: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    platform_description: str | None = None
    allows_owner_only_proposal: bool = False

    def properties(self, original: dict[str, Any]) -> dict[str, Any]:
        """A non-mutating projection, used by schema and progressive discovery."""
        output = {}
        for name, original_value in original.items():
            if self.fields is not None and name not in self.fields:
                continue
            value = self.property_overrides.get(name, original_value)
            output[name] = (
                {**value, "enum": list(self.options[name])}
                if name in self.options
                else value
            )
        return output


async def granted_bindings(
    candidates: dict[str, NativeToolBinding],
) -> dict[str, NativeToolBinding]:
    """同一次筛选只查询一次共享授权，不跨回合、不跨执行缓存。"""
    grants = {}
    result = {}
    for name, binding in candidates.items():
        if binding.available not in grants:
            grants[binding.available] = await binding.available()
        if grants[binding.available]:
            result[name] = binding
    return result


@dataclass(frozen=True, slots=True)
class NativeGroupReader:
    """Already bound to one platform, Bot and chat; no model-supplied group ID."""

    allowed: Callable[[], Awaitable[bool]]
    group_info: Callable[[], Awaitable[dict[str, Any]]]
    group_member: Callable[[int], Awaitable[dict[str, Any]]]
    recent_messages: Callable[[int], Awaitable[list[dict[str, Any]]]] | None = None
    search_memory: Callable[[str, int], Awaitable[list[AgentMemory]]] | None = None

    group_admins: Callable[[], Awaitable[list[dict[str, Any]]]] | None = None
    group_member_search: Callable[[str], Awaitable[list[dict[str, Any]]]] | None = None
    bindings: dict[str, NativeToolBinding] = field(default_factory=dict)
    basic_reads: bool = True
    actor_scope: tuple[int, int] | None = None
    read_grant: Callable[[], Awaitable[bool]] | None = None
    basic_read_tools: frozenset[str] = frozenset({"get_group_info", "get_group_member"})
    discover_bindings: bool = True

    @property
    def tools(self) -> frozenset[str]:
        names = set(self.bindings)
        if names and self.discover_bindings:
            names.add("discover_tools")
        if not self.basic_reads:
            return frozenset(names)
        names.update(self.basic_read_tools)
        if self.group_admins is not None:
            names.add("list_group_admins")
        if self.group_member_search is not None:
            names.add("find_group_member")
        if self.recent_messages is not None:
            names.update(("get_recent_group_messages", "get_message"))
        if self.search_memory is not None:
            names.add("search_group_memory")
        return frozenset(names)

    async def permits(self, name: str) -> bool:
        if name not in self.tools or not await self.allowed():
            return False
        if name in self.bindings:
            return await self.bindings[name].available()
        if name == "discover_tools":
            return bool(self.bindings)
        return self.read_grant is None or await self.read_grant()

    async def visible_tools(self) -> frozenset[str]:
        if not await self.allowed():
            return frozenset()
        granted = await granted_bindings(self.bindings)
        reads = self.basic_reads and (
            self.read_grant is None or await self.read_grant()
        )
        return replace(self, bindings=granted, basic_reads=reads).tools

    @property
    def actions(self) -> frozenset[str]:
        from .registry import TOOL_BY_NAME

        actions = {
            action for binding in self.bindings.values() for action in binding.actions
        }
        for name in self.bindings:
            actions.update(TOOL_BY_NAME[name].actions)
        if not self.basic_reads:
            return frozenset(actions)
        for name in self.basic_read_tools:
            actions.update(TOOL_BY_NAME[name].actions)
        if self.group_admins is not None or self.group_member_search is not None:
            actions.add("get_group_member_list")
        if self.recent_messages is not None:
            actions.update(("get_group_msg_history", "get_msg"))
        return frozenset(actions)


@dataclass(slots=True)
class ToolExecutionContext:
    """同一 Agent 回合内可复用的权限/能力快照。

    普通工具复用 ``capabilities`` 与 ``actor_can_manage``；privileged/critical
    仍由执行器在真正副作用前刷新这两个安全事实。
    """

    bot: Any
    group_id: int
    actor_user_id: int | None
    session: Any
    capabilities: BotGroupCapabilities
    actor_can_manage: bool | None = None
    native_group_reader: NativeGroupReader | None = None
    privileged_allowlist: frozenset[str] | None = None
    # 本轮触发消息中调用者本人写的正文；critical 工具据此校验显式动作意图。
    # 主动/后台任务保持 None，因此永远无法执行 critical 工具。
    current_intent_text: str | None = None
    # 本回合写操作去重/次数账本；with_capabilities() 复制上下文时共享同一个账本。
    ledger: ToolCallLedger = field(default_factory=ToolCallLedger)
    # 本轮触发消息里的附件（``sandbox_inbox.Attachment``，含原始媒体引用，只在
    # 进程内）；入箱工具与 run_python 首次运行据此把附件放进工作区。
    attachments: tuple[Any, ...] = ()
    # 附件 id → 已入箱的工作区相对路径；与 ledger 一样在复制上下文时共享。
    inbox: dict[str, str] = field(default_factory=dict)
    inbox_attempted: bool = False

    async def actor_is_admin(self) -> bool:
        if self.actor_can_manage is not None:
            return self.actor_can_manage
        if self.actor_user_id is None:
            return False
        from ..adapters.qq.capabilities import user_can_manage_group

        return await user_can_manage_group(self.bot, self.group_id, self.actor_user_id)

    def with_capabilities(
        self, capabilities: BotGroupCapabilities
    ) -> ToolExecutionContext:
        return replace(self, capabilities=capabilities)


@dataclass(frozen=True, slots=True)
class ToolHandlerResult:
    """handler 对执行器返回的内部元数据，不直接暴露给模型。"""

    result: Any
    mutated_db: bool = False
    needs_commit: bool = False
    immediate_commit: bool = False
    ends_turn: bool = False
    # 副作用其实没有发生（例如同名文件夹已存在），执行器据此退还预扣配额。
    refund_quota: bool = False
    delivery_confirmed: bool | None = None


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    """工具执行后的模型 payload 与事务/收尾元数据。"""

    payload: dict[str, Any]
    mutated_db: bool = False
    needs_commit: bool = False
    immediate_commit: bool = False
    ends_turn: bool = False


__all__ = [
    "NativeGroupReader",
    "NativeToolBinding",
    "ToolExecutionContext",
    "ToolExecutionResult",
    "ToolHandlerResult",
]
