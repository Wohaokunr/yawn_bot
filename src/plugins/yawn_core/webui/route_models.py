# ruff: noqa: TID252,TRY003
"""WebUI API request models shared by route modules."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from ..yawn_agent.prompts.persona import PersonaCard  # noqa: TC001


class LoginBody(BaseModel):
    token: str = Field(min_length=1, max_length=4096)
    # 勾选“自动登录”：长效 Cookie，下次打开免登录
    remember: bool = False


class GuestAccessPatch(BaseModel):
    enabled: bool


class GuestGroupAccessPatch(BaseModel):
    allowed: bool


class FeatureOverrideBody(BaseModel):
    override: bool | None


class FeatureBatchBody(BaseModel):
    """批量设置功能覆盖：ids 是群或用户的内部编号（字符串避免 JS 大数精度问题）。"""

    model_config = ConfigDict(populate_by_name=True)

    ids: list[str] = Field(min_length=1, max_length=100)
    feature: str = Field(min_length=1, max_length=64)
    override: bool | None


class GroupFeatureResetBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    include_agent: bool = Field(default=False, alias="includeAgent")


class AffinityAdjustBody(BaseModel):
    delta: int = Field(ge=-500, le=500)
    note: str = Field(default="", max_length=100)


class PrivateAgentPatchBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    auto_paused: bool = Field(alias="autoPaused")


class EnvironmentChange(BaseModel):
    key: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$", max_length=128)
    value: str | None = Field(default=None, max_length=16384)


class EnvironmentProviderPatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    proxy_pool: bool = Field(default=False, alias="proxyPool")
    base_url: str = Field(min_length=1, max_length=2048, alias="baseUrl")
    api_key: str | None = Field(
        default=None, min_length=1, max_length=4096, alias="apiKey"
    )


class TelegramSettingsPatch(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    token: SecretStr | None = Field(default=None, max_length=4096)
    proxy: SecretStr | None = Field(default=None, max_length=4096)
    mode: Literal["polling", "webhook"] | None = None
    disable: bool = False
    clear_proxy: bool = Field(default=False, alias="clearProxy")

    @model_validator(mode="before")
    @classmethod
    def known_fields(cls, data: object) -> object:
        # Do not reflect a caller-supplied key in validation error locations.
        if isinstance(data, dict) and data.keys() - {
            "version",
            "mode",
            "token",
            "proxy",
            "disable",
            "clearProxy",
        }:
            raise ValueError("请求包含不支持的字段")
        return data


class EnvironmentPatch(BaseModel):
    version: str = Field(min_length=64, max_length=64)
    changes: list[EnvironmentChange] = Field(default_factory=list, max_length=256)
    providers: list[EnvironmentProviderPatch] | None = Field(
        default=None, min_length=1, max_length=17
    )

    @model_validator(mode="after")
    def require_changes(self) -> "EnvironmentPatch":
        if not self.changes and self.providers is None:
            raise ValueError("至少提交一个配置变更")
        return self


class LLMConnectionTestBody(BaseModel):
    proxy_pool: bool | None = Field(default=None, alias="proxyPool")
    api: Literal["chat", "responses", "decisions"] = "chat"
    model_config = ConfigDict(populate_by_name=True)

    provider_id: str = Field(
        pattern=r"^[a-z][a-z0-9_-]{0,31}$", alias="providerId"
    )
    base_url: str | None = Field(default=None, max_length=2048, alias="baseUrl")
    api_key: str | None = Field(
        default=None, min_length=1, max_length=4096, alias="apiKey"
    )
    model: str = Field(min_length=1, max_length=256)



def _reject_explicit_null(
    value: object, info: ValidationInfo, nullable: frozenset[str]
) -> object:
    """PATCH 中显式传 null 的非空字段直接 422，避免关掉开关或写库 500。

    字段级校验器只对请求里出现的字段运行，未提交的字段仍保持“不修改”。
    """

    if value is None and info.field_name not in nullable:
        raise ValueError("该字段不能为 null")
    return value


class AgentConfigPatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    version: str | None = None
    enabled: bool | None = None
    reply_trigger_enabled: bool | None = Field(
        default=None, alias="replyTriggerEnabled"
    )
    explicit_wakeup_enabled: bool | None = Field(
        default=None, alias="explicitWakeupEnabled"
    )
    proactive_enabled: bool | None = Field(default=None, alias="proactiveEnabled")
    proactive_probability: float | None = Field(
        default=None, ge=0, le=1, alias="proactiveProbability"
    )
    proactive_active_enabled: bool | None = Field(
        default=None, alias="proactiveActiveEnabled"
    )
    short_conversation_enabled: bool | None = Field(
        default=None, alias="shortConversationEnabled"
    )
    proactive_active_probability: float | None = Field(
        default=None, ge=0, le=1, alias="proactiveActiveProbability"
    )
    proactive_active_window_minutes: int | None = Field(
        default=None, ge=1, le=1440, alias="proactiveActiveWindowMinutes"
    )
    idle_threshold_minutes: int | None = Field(
        default=None, ge=1, le=10080, alias="idleThresholdMinutes"
    )
    cooldown_minutes: int | None = Field(
        default=None, ge=0, le=10080, alias="cooldownMinutes"
    )
    daily_limit: int | None = Field(default=None, ge=0, le=1000, alias="dailyLimit")
    raw_retention_days: int | None = Field(
        default=None, ge=1, le=365, alias="rawRetentionDays"
    )
    cross_group_visibility: Literal["isolated", "public_summary"] | None = Field(
        default=None, alias="crossGroupVisibility"
    )
    media_cache_enabled: bool | None = Field(default=None, alias="mediaCacheEnabled")
    admin_tool_daily_limit: int | None = Field(
        default=None, ge=1, le=1000, alias="adminToolDailyLimit"
    )
    critical_tool_daily_limit: int | None = Field(
        default=None, ge=1, le=100, alias="criticalToolDailyLimit"
    )
    tool_allowlist: list[
        Literal[
            "mute_member",
            "unmute_member",
            "recall_message",
            "recall_bot_message",
            "create_group_announcement",
            "send_file",
            "set_essence_message",
            "remove_essence_message",
            "delete_group_notice",
            "set_group_card",
            "set_special_title",
            "set_group_name",
            "create_group_folder",
            "kick_member",
            "set_whole_group_mute",
            "set_group_admin",
            "delete_group_file",
            "move_group_file",
            "rename_group_file",
            "delete_group_folder",
            "get_person_profile",
            "get_my_relationship",
            "forget_about_me",
        ]
    ] | None = Field(default=None, alias="toolAllowlist")

    @field_validator("tool_allowlist")
    @classmethod
    def unique_tools(cls, value: list[str] | None) -> list[str] | None:
        if (
            value
            and "get_person_profile" not in value
            and {"get_my_relationship", "forget_about_me"}.intersection(value)
        ):
            raise ValueError("请先允许成员在私聊查询本群自己的画像")
        return list(dict.fromkeys(value)) if value is not None else None

    @field_validator("*")
    @classmethod
    def reject_explicit_null(cls, value: object, info: ValidationInfo) -> object:
        return _reject_explicit_null(value, info, frozenset({"version"}))


class PersonaPatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    version: str | None = None
    enabled: bool
    card: PersonaCard


class PersonaApplyTemplateBody(BaseModel):
    """把人设库里的一张卡复制到本群并切换为本群自定义。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    version: str | None = None
    template_id: int = Field(alias="templateId", ge=1)
    template_version: str | None = Field(default=None, alias="templateVersion")


class PersonaTemplateCreateBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    name: str = Field(min_length=1, max_length=32)
    card: PersonaCard
    is_global: bool = Field(default=False, alias="isGlobal")


class PersonaTemplatePatchBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    version: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=32)
    card: PersonaCard | None = None
    is_global: bool | None = Field(default=None, alias="isGlobal")


PromptOverrideMode = Literal[
    "replace", "append", "prepend", "disable", "builtin", "inherit"
]


def _nonzero_id(value: int) -> int:
    if value == 0:
        raise ValueError("编号不能为 0")
    return value


EntityId = Annotated[
    int, Field(ge=-(2**63), le=2**63 - 1), AfterValidator(_nonzero_id)
]


class PromptDraftOverride(BaseModel):
    """未保存的提示词分段草稿（只用于预览）。"""

    mode: PromptOverrideMode
    text: str = Field(default="", max_length=12_000)


class PromptOverrideBody(BaseModel):
    """保存一个提示词分段的覆盖。"""

    model_config = ConfigDict(populate_by_name=True)

    scope: Literal["global", "group"] = "global"
    group_id: EntityId | None = Field(default=None, alias="groupId")
    mode: Literal["replace", "append", "prepend", "disable", "builtin"]
    text: str = Field(default="", max_length=12_000)
    note: str = Field(default="", max_length=200)
    confirm_safety: bool = Field(default=False, alias="confirmSafety")
    expected_revision: int | None = Field(default=None, alias="expectedRevision", ge=0)

    @model_validator(mode="after")
    def group_scope_needs_id(self) -> "PromptOverrideBody":
        if self.scope == "group" and self.group_id is None:
            raise ValueError("本群范围需要 groupId")
        return self


class PromptBulkChange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    section_id: str = Field(alias="sectionId", min_length=1, max_length=96)
    mode: PromptOverrideMode
    text: str = Field(default="", max_length=12_000)
    note: str = Field(default="", max_length=200)


class PromptBulkBody(BaseModel):
    """批量改分段：一键删除安全段、整类恢复默认、导入。全部通过校验才写入。"""

    model_config = ConfigDict(populate_by_name=True)

    scope: Literal["global", "group"] = "global"
    group_id: EntityId | None = Field(default=None, alias="groupId")
    changes: list[PromptBulkChange] = Field(default_factory=list, max_length=400)
    confirm_safety: bool = Field(default=False, alias="confirmSafety")
    expected_revision: int | None = Field(default=None, alias="expectedRevision", ge=0)
    replace_scope: bool = Field(default=False, alias="replaceScope")

    @model_validator(mode="after")
    def group_scope_needs_id(self) -> "PromptBulkBody":
        if self.scope == "group" and self.group_id is None:
            raise ValueError("本群范围需要 groupId")
        return self


class AgentDebugRunBody(BaseModel):
    """无副作用的 Agent 提示词回放或模拟试跑。"""

    model_config = ConfigDict(populate_by_name=True)

    mode: Literal["dialogue", "active", "warmup", "followup"] = "dialogue"
    message_id: int | None = Field(default=None, alias="messageId")
    text: str | None = Field(default=None, max_length=4000)
    actor_user_id: Annotated[int, Field(gt=0)] | None = Field(
        default=None, alias="actorUserId"
    )
    run_model: bool = Field(default=False, alias="runModel")
    persona_draft: PersonaCard | None = Field(
        default=None, alias="personaDraft"
    )
    # 提示词分段草稿：{section_id: {mode, text}}，只影响这一次调试构建。
    prompt_scope: Literal["group", "global"] = Field(
        default="group", alias="promptScope"
    )
    prompt_overrides: dict[str, PromptDraftOverride] | None = Field(
        default=None, alias="promptOverrides", max_length=400
    )

    @model_validator(mode="after")
    def require_one_source(self) -> "AgentDebugRunBody":
        has_history = self.message_id is not None
        has_simulation = (
            bool((self.text or "").strip()) or self.actor_user_id is not None
        )
        if has_history == has_simulation:
            raise ValueError("请选择一条历史消息，或同时填写模拟消息和发言人")
        if has_simulation and (
            not (self.text or "").strip() or self.actor_user_id is None
        ):
            raise ValueError("模拟消息必须同时填写 text 和 actorUserId")
        if self.text is not None:
            self.text = self.text.strip()
        return self


class MemoryCreateBody(BaseModel):
    """手动新增记忆；manual/core 是运维置顶事实，无整理任务回写。"""

    model_config = ConfigDict(populate_by_name=True)

    type: Literal["summary", "profile", "manual", "core"]
    key: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=2000)
    subject_user_id: EntityId | None = Field(default=None, alias="subjectUserId")
    related_user_ids: list[EntityId] = Field(
        default_factory=list, max_length=100, alias="relatedUserIds"
    )
    salience: float = Field(default=0.7, ge=0, le=1)
    confidence: float = Field(default=0.9, ge=0, le=1)
    expires_in_days: int | None = Field(
        default=None, ge=1, le=3650, alias="expiresInDays"
    )


class MemoryPatchBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    version: str | None = None
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    salience: float | None = Field(default=None, ge=0, le=1)
    confidence: float | None = Field(default=None, ge=0, le=1)
    # null 表示“永不过期”，是合法取值。
    expires_in_days: int | None = Field(
        default=None, ge=1, le=3650, alias="expiresInDays"
    )

    @field_validator("*")
    @classmethod
    def reject_explicit_null(cls, value: object, info: ValidationInfo) -> object:
        return _reject_explicit_null(
            value, info, frozenset({"version", "expires_in_days"})
        )


class PrivacyPatchBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    opted_out: bool = Field(alias="optedOut")


class RelationCreateBody(BaseModel):
    """手动新增关系边；manual 来源的边不会被整理任务与重建覆盖。"""

    model_config = ConfigDict(populate_by_name=True)

    subject_user_id: EntityId = Field(alias="subjectUserId")
    object_user_id: EntityId = Field(alias="objectUserId")
    also_reverse: bool = Field(default=False, alias="alsoReverse")
    type: str = Field(min_length=1, max_length=32)
    note: str = Field(default="", max_length=200)
    confidence: float = Field(default=0.9, ge=0, le=1)


class RelationBatchBody(BaseModel):
    """批量操作本群可见关系，每次最多 200 条。"""

    ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=200)


class RelationPatchBody(BaseModel):
    """只能在原两位成员间改变方向。传目标主体，重复提交时不会再次翻转。"""

    model_config = ConfigDict(populate_by_name=True)

    subject_user_id: EntityId | None = Field(default=None, alias="subjectUserId")
    type: str | None = Field(default=None, min_length=1, max_length=32)
    note: str | None = Field(default=None, max_length=200)
    confidence: float | None = Field(default=None, ge=0, le=1)


class BondPatchBody(BaseModel):
    """管理员修改 Bot 与某成员的关系；改过的字段自动锁定，整理任务不再覆盖。"""

    model_config = ConfigDict(populate_by_name=True)

    label: str | None = Field(default=None, max_length=16)
    member_calls_bot: str | None = Field(
        default=None, alias="memberCallsBot", max_length=12
    )
    bot_calls_member: str | None = Field(
        default=None, alias="botCallsMember", max_length=12
    )
    tone: str | None = Field(default=None, max_length=40)
    note: str | None = Field(default=None, max_length=120)
    inside_jokes: list[Annotated[str, Field(max_length=40)]] | None = Field(
        default=None, alias="insideJokes", max_length=5
    )
    boundaries: list[Annotated[str, Field(max_length=40)]] | None = Field(
        default=None, max_length=5
    )
    affinity: float | None = Field(default=None, ge=-1, le=1)
    trust: float | None = Field(default=None, ge=0, le=1)
    # 显式解锁：让这些字段重新交给整理任务维护。
    unlock: list[str] | None = Field(default=None, max_length=12)


class BondMomentBody(BaseModel):
    """管理员手动补一段 Bot 与成员的共同经历。"""

    content: str = Field(min_length=1, max_length=120)
