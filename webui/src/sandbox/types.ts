// 代码沙箱管理页的接口类型；字段与后端 webui/sandbox.py（camelCase 化后的 runner 返回）一致。

export type SandboxState = "ready" | "paused" | "unsafe" | "offline" | "disabled";

export type SandboxRunStatus =
  | "ok"
  | "error"
  | "timeout"
  | "cpu_limit"
  | "memory_limit"
  | "disk_limit"
  | "output_limit"
  | "killed"
  | "cancelled"
  | "rejected"
  | "busy";

export type SandboxFileKind =
  | "image"
  | "vector"
  | "audio"
  | "midi"
  | "video"
  | "table"
  | "text"
  | "document"
  | "archive"
  | "other";

export interface SandboxIsolation {
  isolated: boolean;
  checks: {
    networkDisabled: boolean;
    /** 1.2 起：容器没网，或有网但内网被防火墙挡住。 */
    networkGuarded?: boolean;
    privilegeDrop: boolean;
    readonlyRoot: boolean | null;
    noNewPrivileges: boolean | null;
    childReaper?: boolean;
  };
  networkInterfaces: string[];
  capabilities?: string | null;
  seccomp?: string | null;
  transport?: string;
}

export interface SandboxHealth {
  ok: boolean;
  version: string;
  api: number;
  python: string;
  packages: Array<{ name: string; version: string }>;
  packageCount: number;
  isolation: SandboxIsolation;
  acceptingRuns: boolean;
  ceilings: Record<string, number>;
  concurrency: number;
  queueLimit: number;
  running: number;
  waiting: number;
  retentionDays: number;
  maxUploadMb: number;
  /** runner 声明的可选能力（1.1.0 起）：rename、mkdir、upload_guard…；旧 runner 没有。 */
  features?: string[];
  /** 1.2 起：出网策略状态（netpolicy.report）。 */
  network?: SandboxNetwork;
}

export interface SandboxNetwork {
  attached: boolean;
  control: boolean;
  blockPrivate: boolean;
  defaultAllowed: boolean;
  guarded: boolean;
  ipv6: boolean;
  blockedWorkspaces: number;
  error: string | null;
}

export interface SandboxSettings {
  enabled: boolean;
  groupMode: "all" | "allowlist";
  allowedGroups: string[];
  blockedGroups: string[];
  adminOnly: boolean;
  memberDailyRuns: number;
  groupDailyRuns: number;
  memberCooldownSeconds: number;
  timeoutSeconds: number;
  memoryMb: number;
  diskQuotaMb: number;
  maxOutputChars: number;
  maxShareMb: number;
  allowUnisolated: boolean;
  inboxEnabled: boolean;
  inboxAutoImport: SandboxInboxMode;
  inboxTypes: SandboxInboxType[];
  inboxMaxFileMb: number;
  inboxMaxPerTurn: number;
  inboxHistoryMinutes: number;
  inboxGroupDailyMb: number;
  /** 私聊虚拟电脑（每人一个工作区 p<QQ>）。 */
  privateEnabled: boolean;
  privateDailyRuns: number;
  privateInbox: boolean;
  privateInboxDailyMb: number;
  privateInboxMaxFileMb: number;
  privateDiskQuotaMb: number;
  privateFileMb: number;
  /** 私聊虚拟电脑能否上外网（默认开）；群聊默认关。 */
  privateNetwork: boolean;
  groupNetwork: boolean;
}

export type SandboxInboxMode = "always" | "sandbox_turns" | "off";
export type SandboxInboxType = "image" | "file" | "record" | "video";
export type SandboxInboxStatus = "imported" | "reused" | "failed" | "skipped" | "removed";

export interface SandboxInboxSummary {
  day: string;
  total: number;
  imported: number;
  reused: number;
  failed: number;
  skipped: number;
  bytes: number;
  byReason: Record<string, number>;
  byType: Record<string, number>;
  byVia: Record<string, number>;
  byGroup: Record<string, number>;
}

export interface SandboxInboxEvent {
  at: number;
  day?: string;
  groupId: string | null;
  groupName?: string | null;
  workspace: string | null;
  userId?: string;
  senderId?: string;
  messageId?: string;
  index?: number;
  mediaType: SandboxInboxType;
  source?: string;
  name?: string;
  size?: number;
  status: SandboxInboxStatus;
  reason?: string;
  via?: string;
  path?: string;
  kind?: string;
  durationMs?: number;
  trigger?: string;
}

export interface SandboxInboxPage {
  items: SandboxInboxEvent[];
  summary: SandboxInboxSummary;
  reasons: Record<string, { message: string; hint: string }>;
  hosts: string[];
  localRoots: boolean;
  settings: {
    enabled: boolean;
    autoImport: SandboxInboxMode;
    types: SandboxInboxType[];
    maxFileMb: number;
    maxPerTurn: number;
    historyMinutes: number;
    groupDailyMb: number;
  };
}

export interface SandboxUsageRow {
  groupId: string;
  groupName?: string | null;
  userId?: string;
  runs: number;
}

export interface SandboxUsage {
  day: string | null;
  totalRuns: number;
  groups: SandboxUsageRow[];
  members: SandboxUsageRow[];
  groupLimit: number;
  memberLimit: number;
  private: Array<{ workspace: string; runs: number; inboxBytes: number }>;
  privateLimit?: number;
}

export interface ComputerKit {
  pack: string;
  title: string;
  what: string;
  note?: string;
  capabilities: { name: string; does: string; args: string; required: string[]; notes: Record<string, string> }[];
}

export interface SandboxStatus {
  consoleAvailable: boolean;
  state: SandboxState;
  online: boolean;
  configured: boolean;
  transport: "unix" | "tcp" | "disabled";
  error: { code: string; message: string } | null;
  health: SandboxHealth | null;
  settings: SandboxSettings;
  usage: { groups: number; groupRuns: number; privateRuns: number };
  /** 旧后端没有这个字段。 */
  inbox?: { enabled: boolean; autoImport: SandboxInboxMode; today: Partial<SandboxInboxSummary> };
}

export interface SandboxRunMeta {
  source?: "agent" | "webui" | string;
  groupId?: number | string;
  userId?: number | string;
  purpose?: string;
}

export interface SandboxActiveRun {
  runId: string;
  workspace: string;
  startedAt: number;
  elapsedMs: number;
  meta: SandboxRunMeta;
  limits: Record<string, number>;
  phase: "queued" | "running" | string;
  groupId?: string | null;
  groupName?: string | null;
}

export interface SandboxRunSummary {
  runId: string;
  workspace: string;
  status: SandboxRunStatus;
  exitCode: number | null;
  signal: string | null;
  startedAt: number;
  durationMs: number;
  cpuMs: number;
  maxRssKb: number;
  message: string;
  meta: SandboxRunMeta;
  codeLines: number;
  preview: string;
  fileCount: number;
  groupId?: string | null;
  groupName?: string | null;
}

export interface SandboxRunFile {
  path: string;
  size: number;
  kind: SandboxFileKind;
  created?: boolean;
  mime?: string;
}

export interface SandboxRunDetail extends SandboxRunSummary {
  finishedAt?: number;
  queueMs: number;
  limits: Record<string, number>;
  files: SandboxRunFile[];
  code: string;
  codeTruncated: boolean;
  stdout: string;
  stderr: string;
}

/** 控制台直接执行的结果（与运行详情相似，但输出未经历史截断）。 */
export interface SandboxRunResult {
  runId: string;
  workspace: string;
  status: SandboxRunStatus;
  exitCode: number | null;
  signal: string | null;
  stdout: string;
  stderr: string;
  stdoutTruncated: boolean;
  stderrTruncated: boolean;
  startedAt: number;
  durationMs: number;
  queueMs: number;
  cpuMs: number;
  maxRssKb: number;
  files: SandboxRunFile[];
  filesTruncated: boolean;
  message: string;
  limits: Record<string, number>;
  usage: { bytes?: number; files?: number };
}

export interface SandboxRunsPage {
  items: SandboxRunSummary[];
  active: SandboxActiveRun[];
  nextBefore: number | null;
}

export interface SandboxStats {
  resources: {
    memory: { current: number | null; max: number | null; peak: number | null };
    pids: { current: number | null; max: number | null };
    cpu: { usageUsec: number | null; quotaCores: number | null; count: number | null; load: number[] | null };
    disk: { total: number; used: number; free: number } | null;
    uptimeSeconds: number;
  };
  workspaces: { count: number; bytes: number; files: number };
  runs: {
    windowSeconds: number;
    total: number;
    byStatus: Record<string, number>;
    byWorkspace: Record<string, number>;
    durationP50Ms: number;
    durationP95Ms: number;
    hourly: number[];
    hourlyErrors: number[];
  };
  active: SandboxActiveRun[];
  lastPrune: { at: number; removed: number; retentionDays: number } | null;
  topWorkspaces: Array<{ workspace: string; runs: number; groupId?: string | null; groupName?: string | null }>;
}

export interface SandboxWorkspace {
  id: string;
  bytes: number;
  files: number;
  lastModified: number | null;
  running: boolean;
  groupId?: string | null;
  groupName?: string | null;
}

export interface SandboxFileEntry {
  path: string;
  size: number;
  mtime: number;
  kind: SandboxFileKind;
  mime: string;
}

export interface SandboxDirSummary {
  path: string;
  files: number;
  bytes: number;
}

export interface SandboxFileListing {
  items: SandboxFileEntry[];
  total: number;
  usage: { bytes: number; files: number };
  /** 带 dirs=1 请求且 runner ≥1.1.0 时才有。 */
  dirs?: SandboxDirSummary[];
}

export interface SandboxPackages {
  python: string;
  implementation: string;
  highlights: Array<{ name: string; version: string }>;
  total: number;
  all: Record<string, string>;
}
