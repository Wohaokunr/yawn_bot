import type { PromptSnapshot, PromptSpan } from "./agent-prompts/prompt-meta";

export interface PlatformBot {
  account: string;
  mode: "unknown" | "polling" | "webhook" | "reverse_ws";
  privacyMode?: string;
  groupAdmin?: string;
}

export interface PlatformStatus {
  platform: string;
  enabled: boolean;
  online: boolean;
  bots: PlatformBot[];
  lastError: string | null;
}

export interface PlatformActivity {
  messages24h: number;
  activeGroups24h: number;
  agentResponseGroups24h: number;
  proactiveToday: number;
  adminToolToday: number;
}

export interface Overview {
  platforms: PlatformStatus[];
  activePlatforms: import("./auth-session").Platform[];
  platformCounts: Record<string, { groups: number; users: number; enabledAgents: number }>;
  bots: string[];
  plugins: { id?: string; name: string; state: "loaded" | "missing" | "disabled" | "failed"; detail?: string | null }[];
  counts: { groups: number; users: number; enabledAgents: number };
  recentAgentActions: Array<Pick<AgentAudit, "id" | "groupId" | "groupName" | "platform" | "toolName" | "result" | "outcome" | "createdAt">>;
  metrics: { counters: unknown[]; histograms: unknown[] };
  stats: OverviewStats;
  generatedAt: string;
}

export interface OverviewStats {
  ai: {
    requestsTotal: number;
    success: number;
    failed: number;
    successRate: number | null;
    byOutcome: { outcome: string; count: number }[];
    avgDurationMs: number | null;
    p95DurationMs: number | null;
    degradations: number;
    health: {
      operation: string;
      consecutiveFailures: number;
      lastFailureOutcome: string | null;
    }[];
  };
  llm: {
    routes: LLMRouteStatus[];
    unconfiguredProviders: string[];
  };
  activity: PlatformActivity & {
    seriesStart: string;
    hourly: { platform: string; hour: string; members: number; bot: number }[];
    byPlatform: Record<string, Partial<PlatformActivity>>;
  };
  memory: {
    compactingGroups: number;
    rebuildRequired: number;
    failingGroups: number;
    recentError: { groupId: string; error: string; at: string | null } | null;
  };
  games: {
    live: { rpg: LiveGameCount; werewolf: LiveGameCount };
    endedToday: { rpg: number | null; werewolf: number | null };
  };
  jobs: {
    fanqie: { available: boolean; byStatus: Record<string, number> };
    reminderErrors: number;
  };
  uptime: { startedAt: string; uptimeSeconds: number };
}

export interface LiveGameCount {
  available: boolean;
  count: number;
}

export interface GroupSummary {
  platform?: string;
  groupId: string;
  groupName?: string | null;
  firstSeenAt: string;
  lastActiveAt?: string | null;
  memberCount: number;
  agentEnabled: boolean;
}

export interface FeatureState {
  key: string;
  name: string;
  override: boolean | null;
  inherited: boolean;
  effective: boolean;
  source: "default" | "group" | "user" | "global_user" | "agent_config";
}

export interface Member {
  userId: string;
  nickname?: string | null;
  groupNickname?: string | null;
  role: string;
  title?: string | null;
  lastSeenAt?: string | null;
  active: boolean;
}

export interface AgentConfig {
  limits?: { maxDaily: number; minCooldown: number; privilegedTools: string[] };
  groupId: string;
  enabled: boolean;
  replyTriggerEnabled: boolean;
  explicitWakeupEnabled: boolean;
  proactiveEnabled: boolean;
  proactiveProbability: number;
  proactiveActiveEnabled: boolean;
  shortConversationEnabled: boolean;
  proactiveActiveProbability: number;
  proactiveActiveWindowMinutes: number;
  idleThresholdMinutes: number;
  cooldownMinutes: number;
  dailyLimit: number;
  rawRetentionDays: number;
  crossGroupVisibility: "isolated" | "public_summary";
  mediaCacheEnabled: boolean;
  adminToolDailyLimit: number;
  criticalToolDailyLimit: number;
  toolAllowlist: string[];
  proactiveToday: number;
  adminToolsToday: number;
  criticalToolsToday: number;
  version: string | null;
}

export interface LLMRouteStatus {
  task: string;
  profile: string;
  provider: string;
  model: string;
  thinking: string;
  reasoningEffort?: string;
  multimodal: string;
  configured: boolean;
}

export interface AgentDiagnosticBlocker {
  code: string;
  severity: "error" | "warning" | "info";
  title: string;
  detail: string;
}

export interface AgentToolQuota {
  adminToday: number;
  adminLimit: number;
  criticalToday: number;
  criticalLimit: number;
  allowlist: string[];
}

// 群对话管线的固定节奏（后端代码常量，只读）。
export interface AgentPipelineConstants {
  callContinuationSeconds: number;
  coalesceWindowSeconds: number;
  maxCoalescedMessages: number;
  conversationDirectQuietSeconds: number;
  conversationQuietSeconds: number;
  conversationMaxSeconds: number;
  conversationMaxBotTurns: number;
  warmupMaxUnanswered?: number;
  warmupBackoffFactor?: number;
  warmupDailyCap?: number;
  warmupDeadGroupHours?: number;
  warmupQuietHours?: [number, number];
  warmupMinIdleMinutes?: number;
}

// 当前这段冷场的暖场状态（与调度器同一套门槛）。
export interface AgentWarmupStatus {
  lastHumanAt: string | null;
  lastBotAt: string | null;
  unanswered: number;
  skips: number;
  lastSkipAt: string | null;
  closed: boolean;
  warmupsToday: number;
  recentTopics: string[];
  dailyCap: number;
  paused: boolean;
  gate: {
    allowed: boolean;
    code: string;
    reason: string;
    idleMinutes: number;
    requiredIdleMinutes: number;
    maxUnanswered: number;
    nextEligibleAt: string | null;
  };
}

export interface AgentActivity {
  groupId: string;
  hours: number;
  buckets: Array<{ hour: string; members: number; bot: number }>;
  totals: { members: number; bot: number; activeMembers: number };
  topMembers: Array<{ userId: string; name: string | null; count: number }>;
  generatedAt: string;
}

export type AuditOutcome = "success" | "skipped" | "failed" | "unknown";

export interface AgentToolUsage {
  groupId: string;
  days: number;
  total: number;
  success: number;
  skipped: number;
  failed: number;
  unknown: number;
  tools: Array<{ toolName: string; success: number; skipped: number; failed: number; unknown: number; total: number }>;
  daily: Array<{ day: string; success: number; skipped: number; failed: number; unknown: number }>;
}

export interface AgentDiagnostics {
  platform: string;
  groupId: string;
  persona?: { source: string; sourceLabel: string; summary: string };
  tools?: AgentToolQuota;
  pipeline?: AgentPipelineConstants;
  effective: {
    enabled: boolean;
    replyTriggerEnabled: boolean;
    explicitWakeupEnabled: boolean;
    proactiveEnabled: boolean;
    proactiveActiveEnabled: boolean;
    proactiveToday: number;
    dailyLimit: number;
    dailyRemaining: number;
    cooldownMinutes: number;
    cooldownRemainingMinutes: number;
    lastAgentAt: string | null;
    lastProactiveAt: string | null;
    activeTopic: string | null;
    mediaCacheEnabled: boolean;
    idleThresholdMinutes?: number;
    proactiveProbability?: number;
    proactiveActiveProbability?: number;
    proactiveActiveWindowMinutes?: number;
    shortConversation: {
      enabled: boolean;
      active: boolean;
      sessionId: number | null;
      topic: string | null;
      botTurns: number;
      evaluations: number;
      consecutiveWaits: number;
    };
    warmup?: AgentWarmupStatus | null;
  };
  memory: AgentMemoryStatus;
  llm: {
    routes: LLMRouteStatus[];
    unconfiguredProviders: string[];
  };
  blockers: AgentDiagnosticBlocker[];
  generatedAt: string;
}

export type AgentCapabilities = {
  platform: "telegram";
  groupId: string;
  offline: boolean;
  native: {
    online: boolean;
    authorized: boolean;
    receivers: number;
    context: boolean;
    memory: boolean;
    interjection: boolean;
    shortConversation: boolean;
  };
} | {
  platform: "qq";
  botId: string | null;
  groupId: string;
  offline: boolean;
  action: {
    cached: boolean;
    role: string | null;
    canManage: boolean;
    actions: string[];
    degraded: boolean;
    lastError: string | null;
    probedAt: number | null;
    cacheRemainingSeconds: number;
  };
  segments: Array<{
    type: string;
    allowed: boolean;
    supported: boolean;
    exposed: boolean;
    forbidden: boolean;
    runtimeUnsupported: boolean;
    lastFailureReason: string | null;
    retryAfterSeconds: number | null;
  }>;
}

export interface PersonaBehavior {
  source: string;
  sociability: number;
  followupTendency: number;
  reactionTendency: number;
  warmupProbabilityScale: number;
  activeProbabilityScale: number;
  maxFollowupBotTurns: number;
  allowSpontaneousReaction: boolean;
  reactionMode: "off" | "restrained" | "normal" | "expressive" | "high" | string;
}

export interface PersonaEmotion {
  schemaVersion: number;
  label: "neutral" | "warm" | "amused" | "curious" | "concerned" | "guarded" | "irritated" | string;
  displayLabel: string;
  valence: number;
  arousal: number;
  intensity: number;
  expressionIntensity: number;
  expressionHint: string;
  source: string;
  reason: string;
  updatedAt: string | null;
  ageMinutesBucket: number;
  eventCount: number;
}

export type PersonaSource = "group" | "global" | "builtin" | "draft";

export interface Persona {
  groupId: string;
  enabled: boolean;
  schemaVersion: number;
  /** 本群卡：跟随全局时是暂存草稿，切回自定义可以继续编辑。 */
  card: PersonaCard;
  /** 实际参与群聊的卡（本群 → 全局人设库 → 内置默认）。 */
  effectiveCard: PersonaCard;
  source: PersonaSource;
  sourceLabel: string;
  globalCard: PersonaCard;
  globalLabel: string;
  trimmedFields?: string[];
  globalSummary: string;
  presets: PersonaPreset[];
  summary: string;
  behavior: PersonaBehavior;
  emotion: PersonaEmotion;
  compiled: string;
  promptTokens: number;
  promptTokenLimit: number;
  trimmed: boolean;
  version: string | null;
}

export interface PersonaCard {
  presetId: string;
  name: string;
  selfName: string;
  userTitle: string;
  identity: string;
  personality: string;
  speakingStyle: string;
  catchphrases: string[];
  likes: string[];
  avoidTopics: string[];
  examples: string[];
  warmth: number;
  humor: number;
  verbosity: number;
  expressiveness: number;
  sociability: number;
  reactionTendency: number;
}

export interface PersonaPreset {
  id: string;
  label: string;
  description: string;
  card: PersonaCard;
}

export interface PersonaPreviewResult {
  compiled: string;
  promptTokens: number;
  promptTokenLimit: number;
  trimmed: boolean;
  trimmedFields?: string[];
  summary: string;
  unsafe: string | null;
}

export interface PersonaTemplate {
  privateUsers?: number;
  isPrivateDefault?: boolean;
  id: string;
  name: string;
  isGlobal: boolean;
  card: PersonaCard;
  summary: string;
  version: string;
  updatedAt: string | null;
}

export interface MemoryItem {
  id: string;
  groupId: string;
  subjectUserId?: string | null;
  scope: string;
  type: string;
  key: string;
  content: string;
  sourceKind: "auto" | "manual";
  evidenceMessageIds: string[];
  provenance: {
    kind: string;
    evidenceCount: number;
    firstObservedAt: string | null;
    lastConfirmedAt: string | null;
  };
  relatedUserIds: string[];
  salience: number;
  confidence: number;
  visibility: string;
  createdAt?: string | null;
  updatedAt: string;
  expiresAt?: string | null;
  /** 被注入 Prompt 或被工具检索命中的次数；访客投影不含此字段。 */
  accessCount?: number;
  lastAccessedAt?: string | null;
  /** 乐观锁版本（不透明字符串）；访客投影不含此字段。 */
  version?: string | null;
}

// 记忆治理状态(口径见后端 webui/service.py agent_memory_status)
export interface AgentMemoryStatus {
  groupId: string;
  runtimeEnabled: boolean;
  pendingMessages: number;
  lastCompactedMessageId: number | null;
  lastCompactedAt: string | null;
  countsByType: Record<string, number>;
  total: number;
  oldestUpdatedAt: string | null;
  newestUpdatedAt: string | null;
  rebuildRequired: boolean;
  lastAttemptAt: string | null;
  lastSuccessAt: string | null;
  lastError: string | null;
  consecutiveFailures: number;
  inFlight: boolean;
  /** 以下为记忆召回/来源统计，旧后端可能缺省。 */
  countsBySource?: Record<string, number>;
  accessTotal?: number;
  accessedMemories?: number;
  expiringWithin7Days?: number;
  weeklySummaries?: number;
  pendingAccessFlush?: number;
}

// 有画像沉淀的成员概览（口径见后端 app.py get_memory_subjects）
export interface MemorySubjectItem {
  userId: string;
  nickname: string;
  groupNickname: string | null;
  counts: { profile: number; core: number; manual: number };
  total: number;
  updatedAt: string;
}

export interface AgentRelationItem {
  id: string;
  groupId?: string;
  subjectUserId: string;
  objectUserId: string;
  type: string;
  sourceKind?: string;
  note: string;
  confidence: number;
  evidenceCount?: number;
  reverseId?: string | null;
  lastSeenAt: string | null;
}

// 关系图谱节点：linked 表示该成员出现在关系边中，degree 为相关边数。
export interface AgentRelationGraphNode {
  agent?: GroupAgentPerspective;
  userId: string;
  nickname: string;
  groupNickname: string | null;
  role: string;
  linked: boolean;
  degree: number;
}

// 列表接口在关系边基础上补的展示字段；mutual 表示存在同类型反向边。
export interface AgentRelationListItem extends AgentRelationItem {
  subjectName?: string;
  objectName?: string;
  mutual?: boolean;
}

// 关系摘要：新增字段旧后端可能缺省，前端一律按可选处理。
export interface AgentRelationSummary {
  edgeCount: number;
  linkedMemberCount: number;
  typeCounts: Array<{ type: string; count: number }>;
  lastSeenAt: string | null;
  avgConfidence?: number | null;
  mutualEdgeCount?: number;
  mentionEdgeCount?: number;
  mutualMentionCount?: number;
  reviewCount?: number;
  freshEdgeCount?: number;
  staleEdgeCount?: number;
  lowConfidenceCount?: number;
  sourceCounts?: Array<{ source: string; count: number }>;
}

export interface GroupAgentPerspective {
  botId?: string;
  name: string;
  place: string;
  interactionMembers?: { callers: number; recipients: number; exchanged: number; regular: number; recent: number };
  contacts: Pick<AgentBondItem, "userId" | "name" | "stage" | "stageLabel" | "label" | "lastInteractionAt">[];
}

export interface AgentRelationGraph {
  agents?: GroupAgentPerspective[];
  background?: { text: string; updatedAt: string | null };
  nodes: AgentRelationGraphNode[];
  edges: AgentRelationItem[];
  meta: { relationTruncated: boolean; memberTruncated?: boolean; receiverUnavailable?: boolean };
}

export interface AgentMessageItem {
  id: string;
  messageId: string;
  groupId: string;
  userId: string;
  senderName: string | null;
  role: string;
  title: string | null;
  text: string;
  receivedAt: string | null;
  expiresAt: string | null;
}

export type AgentDebugMode = "dialogue" | "active" | "warmup" | "followup";

export interface AgentExecutionTraceEvent {
  id: string;
  phase: string;
  label: string;
  status: "planned" | "success" | "failed" | "degraded" | "unknown" | "skipped" | string;
  offsetMs: number;
  durationMs: number | null;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  detail: string | null;
  round: number | null;
}

export interface AgentExecutionTraceSummary {
  traceId: string;
  groupId: string;
  mode: string;
  source: "debug" | "runtime" | string;
  triggerSource: string | null;
  actorUserId: string | null;
  messageId: string | null;
  startedAt: string;
  status: string;
  outcome: string | null;
  durationMs: number | null;
  eventCount: number;
  hasFailure: boolean;
  hasDegradation: boolean;
  hasTool: boolean;
  hasMedia: boolean;
  hasOutboundProblem: boolean;
  /** 触发消息的脱敏短预览（来自 intake 事件），旧后端没有该字段。 */
  preview?: string | null;
  toolNames?: string[];
  llmRounds?: number;
  slowestPhase?: { phase: string; label: string; durationMs: number | null } | null;
  /** 事件数达到单条 Trace 上限，后续事件已被丢弃。 */
  truncated?: boolean;
  /** 抓到的真实模型请求次数（完整提示词）；旧后端没有该字段。 */
  promptCount?: number;
  /** 完整提示词因全局上限已被清掉，只剩摘要。 */
  promptsEvicted?: boolean;
}

export interface AgentExecutionTraceStats {
  groupId: string;
  capacity: number;
  total: number;
  failed: number;
  degraded: number;
  withTools: number;
  withMedia: number;
  outboundProblems: number;
  running: number;
  durationMs: { avg: number | null; p50: number | null; p95: number | null; max: number | null };
  byMode: Record<string, number>;
  byTrigger: Record<string, number>;
  byOutcome: Record<string, number>;
  phases: Array<{ phase: string; count: number; avgMs: number | null; maxMs: number | null; totalMs: number; failures: number }>;
  tools: Array<{ name: string; count: number }>;
  oldestAt: string | null;
  newestAt: string | null;
}

export interface AgentExecutionTrace {
  traceId: string;
  groupId: string;
  mode: string;
  source: "debug" | "runtime" | string;
  triggerSource: string | null;
  actorUserId: string | null;
  messageId: string | null;
  startedAt: string;
  status: string;
  outcome: string | null;
  durationMs: number | null;
  events: AgentExecutionTraceEvent[];
  promptCount?: number;
  promptsEvictedCount?: number;
}

export interface AgentSpeechSimulation {
  status: "policy_only" | "final" | string;
  should_speak: boolean | null;
  action: string;
  scene: string;
  act: string;
  turn_pressure: string;
  target_user_id: string | number | null;
  reply_to_message_id: string | number | null;
  topic: string | null;
  topic_action: string;
  reason: string;
  confidence: number;
  text: string;
  segments: Array<Record<string, unknown>>;
  style: Record<string, unknown>;
  quality: Array<Record<string, unknown>>;
  emotion: unknown;
}

export interface AgentDebugResponse {
  promptVersion: string;
  mode: AgentDebugMode;
  persona: {
    source: "draft" | "persisted";
    persistedSummary: string;
    persistedSource: string;
    persistedCard: PersonaCard;
    appliedCard: PersonaCard;
    persistedBehavior: PersonaBehavior;
    appliedBehavior: PersonaBehavior;
    persistedEmotion: PersonaEmotion;
    appliedEmotion: PersonaEmotion;
  };
  currentTurn: Record<string, unknown>;
  context: {
    messages?: Array<Record<string, unknown>>;
    members?: Array<Record<string, unknown>>;
    memories?: Array<Record<string, unknown>>;
    my_place?: string;
    bot_bonds?: Array<Record<string, unknown>>;
    relations?: string[];
    [key: string]: unknown;
  };
  contextSelection: Array<{
    message_id: string | number | null;
    user_id: string | number | null;
    name: string | null;
    role: string;
    title: string | null;
    text: string;
    text_truncated: boolean;
    minutes_ago: number;
    selected: boolean;
    reason: string;
    score?: number;
  }>;
  contextBudget: Array<Record<string, unknown>>;
  promptMessages: Array<{ role: string; content: unknown }>;
  /** 每个提示词分段落在哪条消息的哪一段（旧后端没有）。 */
  promptSpans?: PromptSpan[];
  /** 与真实请求同格式的完整提示词快照：试跑时是实际请求，仅构建时是“将要发送”。 */
  promptSnapshots?: PromptSnapshot[];
  promptDrafts?: string[];
  tools: Array<Record<string, unknown>>;
  toolPermissions: Array<{
    name: string;
    permissionLevel:
      | "read"
      | "state_write"
      | "message_send"
      | "privileged"
      | "critical";
    exposed: boolean;
    reason: string;
    actions: string[];
  }>;
  route: {
    task: string;
    profile: string;
    provider: string;
    model: string;
    thinking: string;
    reasoningEffort?: string;
    multimodal: string;
    configured: boolean;
  };
  stats: Record<string, unknown>;
  warnings: string[];
  speechSimulation?: AgentSpeechSimulation;
  executionTrace: AgentExecutionTrace;
  result: null | {
    outcome: string;
    text: string;
    toolCalls: Array<{ name: string; arguments: unknown }>;
    finishReason: string | null;
    usage: {
      promptTokens: number | null;
      completionTokens: number | null;
      cachedTokens: number | null;
      cacheMissTokens: number | null;
    };
    durationMs: number;
    decision?: Record<string, unknown>;
    delivery?: AgentDeliveryPreview | null;
  };
}

/** 模型输出真发出去时的分条与停顿（后端 speech_runtime.rhythm_preview）。 */
export interface AgentDeliveryPreview {
  rhythm: "block" | "split" | "burst" | "pop" | string;
  rhythmLabel: string;
  declared: string;
  source: string;
  spreadMs: number;
  parts: Array<{ text: string; delayMs: number }>;
  settings: { mode: string; max_parts: number; pace: number; max_spread_seconds: number };
}

export interface PrivacyItem {
  groupId: string;
  userId: string;
  optedOut: boolean;
  updatedAt: string;
}

export interface AgentAudit {
  groupName?: string | null;
  id: string;
  groupId: string;
  platform?: string | null;
  actorUserId?: string | null;
  traceId?: string | null;
  toolName: string;
  arguments: Record<string, unknown>;
  result: string;
  outcome?: AuditOutcome;
  detail?: string | null;
  createdAt: string;
}

export interface WebAudit {
  id: string;
  requestId: string;
  actorSession: string;
  action: string;
  resourceType: string;
  resourceId?: string | null;
  result: string;
  detail: Record<string, unknown>;
  createdAt: string;
}

export type EnvironmentValueKind = "string" | "boolean" | "integer" | "number" | "json" | "enum";
export type EnvironmentValueSource = "process" | "pinned" | "environment" | "env" | "default";
export type EnvironmentValueFormat =
  | "json-string-list"
  | "csv-list"
  | "bytes"
  | "seconds"
  | "minutes"
  | "hours"
  | "days"
  | "url";

// 后端 environment_schema.field_meta 从目录默认值与说明推断的展示元数据
export interface EnvironmentEntryMeta {
  label: string;
  min: number | null;
  max: number | null;
  format: EnvironmentValueFormat | null;
  suggestions: string[];
  deprecated: boolean;
}

export interface EnvironmentDiagnostic {
  level: "error" | "warning" | "info";
  title: string;
  detail: string;
  keys: string[];
}

export interface EnvironmentEntry {
  key: string;
  section: string;
  description: string;
  value: string | null;
  defaultValue: string | null;
  configured: boolean;
  effectiveConfigured: boolean;
  secret: boolean;
  kind: EnvironmentValueKind;
  options: string[];
  source: EnvironmentValueSource;
  overridden: boolean;
  /** 旧版后端没有这两个字段，前端按缺省处理 */
  meta?: EnvironmentEntryMeta;
  issue?: string | null;
}

export interface LLMProviderSnapshot {
  id: string;
  proxyPool: boolean;
  baseUrl: string;
  builtIn: boolean;
  apiKeyConfigured: boolean;
  apiKeyRootConfigured: boolean;
  baseUrlSource: EnvironmentValueSource;
  apiKeySource: EnvironmentValueSource;
  overridden: boolean;
}

export interface EnvironmentSnapshot {
  file: string;
  version: string;
  environment: string;
  environmentFile: string | null;
  entries: EnvironmentEntry[];
  llmProviders: LLMProviderSnapshot[];
  diagnostics?: EnvironmentDiagnostic[];
  pendingRestart?: boolean;
  restartSupported?: boolean;
}

export interface SystemStatus {
  restartSupported: boolean;
  restartScheduled: boolean;
  pendingRestart: boolean;
  startedAt: number;
  uptimeSeconds: number;
}

export interface EnvironmentPatchResult {
  version: string;
  restartRequired: boolean;
  updatedKeys: string[];
}

export interface LLMConnectionTestResult {
  success: true;
  latencyMs: number;
}

// ── 对局中心:狼人杀 / 跑团(字段口径见后端 webui/games.py) ──

export interface WerewolfLivePlayer {
  seat: number;
  userId: number;
  name: string;
  isAi: boolean;
  alive: boolean;
  isSheriff: boolean;
  role: string | null;
  faction: string | null;
  deathRound: number | null;
  deathCause: string | null;
}

export interface WerewolfLiveGame {
  groupId: number;
  groupName?: string | null;
  hostUserId: number;
  board: string | null;
  phase: string | null;
  phaseLabel: string;
  roundNo: number;
  currentSpeaker: number | null;
  signupCount: number;
  playerCount: number;
  aiCount: number;
  aliveCount: number;
  queueDepth: number;
  pendingCount: number;
  workerAlive: boolean;
  players: WerewolfLivePlayer[];
  signup: { userId: number; name: string; isAi: boolean }[];
}

// 可视化对局事件(内存日志,管理员全可见;口径见 yawn_werewolf/game_log.py)
export interface WerewolfGameEvent {
  seq: number;
  ts: string;
  type: "phase" | "announce" | "death" | "speech" | "vote_tally" | "ai_decision" | "ai_speech" | "system" | string;
  roundNo: number | null;
  phase: string | null;
  seat: number | null;
  userId: number | null;
  name: string | null;
  text: string | null;
  extra: {
    instruction?: string;
    context?: string;
    action?: { kind: string; value: number | null } | null;
    attempt?: number;
    isAi?: boolean;
    scene?: string;
    role?: string;
    deathCause?: string;
    winner?: string;
    votes?: { voterSeat: number; targetSeat: number | null; isSheriff: boolean }[];
    counts?: Record<string, number>;
    [key: string]: unknown;
  };
}

export interface RpgLivePlayer {
  seat: number;
  userId: number;
  charName: string | null;
  confirmed: boolean;
  incapped: boolean;
}

export interface RpgLiveGame {
  groupId: number;
  groupName?: string | null;
  hostUserId: number;
  moduleId: string | null;
  moduleName: string | null;
  phase: string | null;
  phaseLabel: string;
  sceneId: string | null;
  clockText: string;
  exploreRound: number;
  combatRound: number | null;
  currentActorUserId: number | null;
  signupCount: number;
  playerCount: number;
  queueDepth: number;
  pendingCount: number;
  toolsBroken: number;
  workerAlive: boolean;
  players: RpgLivePlayer[];
}

export interface RpgDetailPlayer extends RpgLivePlayer {
  hp: number;
  san: number;
  rerollsLeft: number;
  dmOk: boolean;
}

export interface RpgPlayerPrivate {
  userId: number;
  situationText: string;
  journalText: string;
}

export interface RpgPendingDeduction {
  proposerUserId: number;
  clueIds: string[];
  conclusion: string;
  confirmations: number[];
}

export interface RpgGameDetail {
  game: RpgLiveGame;
  players: RpgDetailPlayer[];
  situationText: string;
  clueBoardText: string;
  groupLog: string[];
  signupUserIds: number[];
  pendingDeduction: RpgPendingDeduction | null;
  completedDeductions: string[];
}

export type RpgActionKind = "SAY" | "WAIT" | "PASS_TURN" | "MODULE_SELECT" | "START_GAME";

export interface RpgReplayEvent {
  sequence: number;
  occurred_at: string;
  event_type: string;
  phase: string | null;
  round: number | null;
  actor_seat: number | null;
  detail: string;
  audience: "public" | "personal";
}

export interface RpgReplay {
  game_id: string;
  game_kind: "rpg" | null;
  view: "public" | "personal";
  viewer_seat: number | null;
  available: boolean;
  reason: string | null;
  title: string;
  started_at: string | null;
  ended_at: string | null;
  summary: Record<string, string>;
  events: RpgReplayEvent[];
  warnings: string[];
}

export interface RpgModuleSummary {
  id: string;
  name: string;
  description: string;
  difficulty: string;
  minPlayers: number;
  maxPlayers: number;
  startScene: string;
  sceneCount: number;
  npcCount: number;
  monsterCount: number;
  clueCount: number;
  deductionCount: number;
  endingCount: number;
  eventCount: number;
  health: RpgModuleHealth;
}

export interface RpgModuleLintIssue {
  severity: "ERROR" | "WARNING" | "INFO";
  section: string;
  path: string;
  message: string;
  hint: string;
}

export interface RpgModuleHealth {
  status: "healthy" | "warning" | "error" | "schema-only";
  schemaValidated: boolean;
  lintAvailable: boolean;
  errorCount: number;
  warningCount: number;
  infoCount: number;
  issues: RpgModuleLintIssue[];
}

export interface RpgModuleDetail extends RpgModuleSummary {
  opening: string;
  genericEndings: boolean;
  time: { start: string; costs: Record<string, number> };
  scenes: {
    id: string;
    name: string;
    narration: string;
    idleNarration: string | null;
    npcs: string[];
    monsters: string[];
    checks: Record<string, unknown>[];
    exits: Record<string, unknown>[];
  }[];
  npcs: {
    id: string;
    name: string;
    publicDesc: string;
    persona: string;
    knows: string[];
    secrets: string[];
    facts: { id: string; name: string; text: string }[];
    socialNodes: Record<string, unknown>[];
    schedule: Record<string, unknown>[];
    [key: string]: unknown;
  }[];
  monsters: Record<string, unknown>[];
  clues: { id: string; name: string; text: string; category: string; sourceHint: string }[];
  deductions: Record<string, unknown>[];
  endings: Record<string, unknown>[];
  events: Record<string, unknown>[];
}

export interface LiveGames {
  werewolf: { available: boolean; games: WerewolfLiveGame[] };
  rpg: { available: boolean; games: RpgLiveGame[] };
}

export interface WerewolfHistoryPlayer {
  seat: number;
  userId: number;
  isAi: boolean;
  role: string;
  faction: string;
  isWinner: boolean | null;
  isSheriff: boolean;
  deathRound: number | null;
  deathCause: string | null;
}

export interface WerewolfHistoryGame {
  id: number;
  groupId: number;
  groupName?: string | null;
  hostUserId: number;
  board: string | null;
  playerCount: number;
  startedAt: string | null;
  endedAt: string | null;
  winnerFaction: string | null;
  endRound: number | null;
  status: "running" | "finished";
  players: WerewolfHistoryPlayer[];
}

export interface RpgHistoryPlayer {
  userId: number;
  charName: string;
  startHp: number;
  startSan: number;
  finalHp: number | null;
  finalSan: number | null;
  isIncapped: boolean;
  survived: boolean | null;
}

export interface RpgHistoryGame {
  id: number;
  groupId: number;
  groupName?: string | null;
  hostUserId: number;
  moduleId: string;
  moduleName: string;
  eventLogId: string | null;
  playerCount: number;
  startedAt: string | null;
  endedAt: string | null;
  endingId: string | null;
  outcome: string | null;
  terminationReason: string | null;
  status: "running" | "finished";
  players: RpgHistoryPlayer[];
}

// ── 番茄小说(字段口径见后端 webui/fanqie.py) ──

export interface FanqieStatus {
  available: boolean;
  limits: {
    maxChapters: number;
    userActiveMax: number;
    groupActiveMax: number;
    queueMax: number;
    searchLimit: number;
    rankLimit: number;
    fileRetentionHours: number;
  } | null;
  active: { queued: number; running: number } | null;
}

export interface FanqieBookSummary {
  bookId: string;
  title: string;
  author: string;
  description: string;
  url: string;
  rank: number | null;
  readCount: number | null;
  wordCount: number | null;
}

export interface FanqieChapterRef {
  index: number;
  itemId: string;
  title: string;
  isLocked: boolean;
}

export interface FanqieRankCategoryGroup {
  gender: string;
  categories: { categoryId: string; name: string }[];
}

export type FanqieJobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export interface FanqieJob {
  platform: "qq" | "telegram";
  id: number;
  bookId: string | null;
  title: string | null;
  author: string | null;
  requesterUserId: string;
  groupId: string | null;
  groupName: string | null;
  startChapter: number;
  endChapter: number;
  totalChapters: number;
  completedChapters: number;
  status: FanqieJobStatus;
  cancelRequested: boolean;
  outputName: string | null;
  sendStatus: string;
  lastError: string | null;
  sendError: string | null;
  createdAt: string | null;
  startedAt: string | null;
  completedAt: string | null;
}

export interface FanqieJobChapter {
  chapterIndex: number;
  itemId: string;
  title: string;
  isLocked: boolean;
  status: string;
  lastError: string | null;
  completedAt: string | null;
}

export interface FanqieJobDetail {
  job: FanqieJob;
  chapters: FanqieJobChapter[];
}

// Bot 视角关系：Bot 自己与某位成员的关系（后端 AgentBotBond）。访客投影只有少数字段。
export type AgentBondStage = "stranger" | "acquaintance" | "familiar" | "friend" | "close" | "strained";

export interface AgentBondItem {
  id: string;
  userId: string;
  botId?: string;
  name: string;
  stage: AgentBondStage;
  stageLabel: string;
  familiarity: number;
  rawFamiliarity?: number;
  affinity?: number;
  trust?: number;
  label: string;
  memberCallsBot?: string;
  botCallsMember?: string;
  tone?: string;
  note?: string;
  insideJokes?: string[];
  boundaries?: string[];
  lockedFields?: string[];
  sourceKind?: string;
  memberToBotCount?: number;
  botToMemberCount?: number;
  exchangeCount?: number;
  positiveCount?: number;
  negativeCount?: number;
  activeDays: number;
  knownDays?: number | null;
  idleDays?: number | null;
  evidenceCount?: number;
  momentCount?: number;
  firstInteractionAt?: string | null;
  lastInteractionAt: string | null;
  lastModelUpdateAt?: string | null;
  updatedAt?: string | null;
}

export interface AgentBondMoment {
  id: string;
  content: string;
  sourceKind: string;
  accessCount: number;
  createdAt: string | null;
  updatedAt: string | null;
  expiresAt: string | null;
}

export interface AgentBondDetail extends AgentBondItem {
  moments?: AgentBondMoment[];
  evidence?: Array<{ id: string; text: string; receivedAt: string | null }>;
  evidenceMissing?: number;
}

export interface AgentBondSummary {
  tableReady: boolean;
  total: number;
  stageCounts: Array<{ stage: AgentBondStage; label: string; count: number }>;
  avgFamiliarity?: number | null;
  avgAffinity?: number | null;
  activeWeekCount?: number;
  top?: Array<{ userId: string; name: string; stage: AgentBondStage; stageLabel: string; familiarity: number; label: string }>;
  strainedCount?: number;
  lockedCount?: number;
  sourceCounts?: Array<{ source: string; count: number }>;
}
