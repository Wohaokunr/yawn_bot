import {
  ApiOutlined,
  BugOutlined,
  ClearOutlined,
  CopyOutlined,
  ReloadOutlined,
  RightOutlined,
  SettingOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { Alert, App as AntApp, Button, Card, Col, Popconfirm, Row, Segmented, Space, Spin, Switch, Tag, Typography } from "antd";
import { useState } from "react";
import { Link } from "react-router-dom";
import { triggerSourceLabel } from "../agent-debug/debug-utils";
import { api } from "../api";
import { AdminEmpty, type ApiQuery, formatTime, QueryErrorAlert, useApiQuery } from "../shared";
import type { AgentActivity, AgentCapabilities, AgentDiagnostics, AgentExecutionTraceSummary } from "../types";
import { AgentSheet, AgentViews } from "./AgentSheet";
import { AgentStatusBar } from "./AgentStatusBar";
import { ActivityChart } from "../activity-chart";
import { diagnosticsReport, healthScore, healthTone, MemoryHealthCard, PersonaMoodCard, ToolUsageCard } from "./CockpitExtras";
import { formatDuration, relativeTime } from "../time";

const { Text } = Typography;

const LLM_TASK_LABELS: Record<string, string> = {
  agent_dialogue: "群聊对话",
  agent_proactive: "主动发言",
  agent_memory: "记忆整理",
  agent_image: "图片理解",
  agent_router: "工具路由",
};

type Navigate = (tab: string, extra?: Record<string, string>) => void;

function traceTone(trace: AgentExecutionTraceSummary): { color: string; label: string } {
  if (trace.hasFailure) return { color: "red", label: "失败" };
  if (trace.hasDegradation || trace.hasOutboundProblem) return { color: "orange", label: "降级" };
  if (trace.status === "running") return { color: "processing", label: "进行中" };
  if (["wait", "close", "interrupted", "skipped"].includes(trace.outcome ?? "")) return { color: "default", label: "未发言" };
  return { color: "green", label: "完成" };
}

function percent(value: number): string {
  return `${Math.round(value * 100)}%`;
}

function ActivityCard({ groupId, onNavigate, phone }: { groupId: string; onNavigate: Navigate; phone: boolean }): React.JSX.Element {
  const [showMembers, setShowMembers] = useState(false);
  const [hours, setHours] = useState(24);
  const query = useApiQuery({
    queryKey: ["agent-activity", groupId, hours],
    fetcher: (signal) => api<AgentActivity>(`/agent/groups/${groupId}/activity?hours=${hours}`, { signal }).then((r) => r.data),
    invalidation: { resources: ["agent_group_data", "agent_member_data"], scope: { groupId } },
  });
  const data = query.data;
  const total = data ? data.totals.members + data.totals.bot : 0;
  const replyShare = data && total ? data.totals.bot / total : null;
  const members = <div className="agent-cockpit-chips">
    {data?.topMembers.map((member) => (
      <button
        key={member.userId}
        type="button"
        className="agent-cockpit-chip"
        onClick={() => {
          setShowMembers(false);
          onNavigate("profiles", { "profiles.userId": member.userId });
        }}
        title="查看成员画像"
      >
        {member.name || member.userId}<em>{member.count}</em>
      </button>
    ))}
  </div>;
  const active = <><span>活跃成员</span><strong>{data?.totals.activeMembers}</strong></>;
  return (
    <Card
      className="agent-cockpit-card"
      title="群聊活跃度"
      extra={<Segmented
        aria-label="统计时段"
        block
        value={hours}
        onChange={(value) => setHours(Number(value))}
        options={[{ value: 6, label: "6h" }, { value: 24, label: "24h" }, { value: 72, label: "3 天" }, { value: 168, label: "7 天" }]}
      />}
    >
      {!data
        ? query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} /> : <Spin />
        : <Spin spinning={query.loading}>
          <div className="agent-cockpit-kpis">
            <div><span>成员消息</span><strong>{data.totals.members}</strong></div>
            <div><span>Bot 回复</span><strong>{data.totals.bot}</strong></div>
            <div>{phone && data.topMembers.length > 0
              ? <button className="agent-active-members" type="button" onClick={() => setShowMembers(true)}>{active}<RightOutlined /></button>
              : active}</div>
            <div><span>回复占比</span><strong>{replyShare === null ? "—" : percent(replyShare)}</strong></div>
          </div>
          <ActivityChart key={hours} data={data.buckets} group
            openHour={(hour) => onNavigate("messages", { "messages.hour": hour })} />
          {data.topMembers.length > 0 && (phone
            ? <AgentSheet title="最活跃成员" open={showMembers} onClose={() => setShowMembers(false)}>{members}</AgentSheet>
            : <div className="agent-cockpit-top">
                <div className="agent-cockpit-subtitle">最活跃成员</div>
                {members}
              </div>)}
        </Spin>}
    </Card>
  );
}

const PULSE_FILTERS: Array<{ value: string; label: string; match: (trace: AgentExecutionTraceSummary) => boolean }> = [
  { value: "all", label: "全部", match: () => true },
  { value: "failed", label: "失败", match: (trace) => trace.hasFailure },
  { value: "degraded", label: "降级", match: (trace) => trace.hasDegradation || trace.hasOutboundProblem },
  { value: "tool", label: "工具", match: (trace) => trace.hasTool },
  { value: "proactive", label: "主动", match: (trace) => String(trace.triggerSource ?? "").startsWith("proactive") },
];

function PulseCard({ groupId, onNavigate }: { groupId: string; onNavigate: Navigate }): React.JSX.Element {
  const [filter, setFilter] = useState("all");
  const query = useApiQuery({
    queryKey: ["agent-execution-pulse", groupId],
    fetcher: (signal) => api<AgentExecutionTraceSummary[]>(`/agent/groups/${groupId}/execution-traces`, { signal }).then((r) => r.data),
    invalidation: { resources: ["agent_config"], scope: { groupId } },
  });
  const rows = (query.data ?? []).filter((trace) => trace.source !== "debug");
  const matcher = PULSE_FILTERS.find((item) => item.value === filter)?.match ?? (() => true);
  const visibleRows = rows.filter(matcher);
  // 未入选或被新消息打断的候选仍可查看，但不能把成功率抬高、把耗时拉低。
  const finished = rows.filter((trace) => trace.durationMs !== null && trace.outcome !== "skipped" && trace.outcome !== "interrupted");
  const failures = finished.filter((trace) => trace.hasFailure).length;
  const degraded = finished.filter((trace) => !trace.hasFailure && (trace.hasDegradation || trace.hasOutboundProblem)).length;
  const avgDuration = finished.length
    ? finished.reduce((sum, trace) => sum + (trace.durationMs ?? 0), 0) / finished.length
    : null;
  return (
    <Card
      className="agent-cockpit-card"
      title="执行脉搏"
      extra={<Button size="small" icon={<ReloadOutlined />} onClick={query.reload} loading={query.refreshing}>刷新</Button>}
    >
      {!query.data
        ? query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} /> : <Spin />
        : <>
          <div className="agent-cockpit-kpis">
            <div><span>最近回合</span><strong>{rows.length}</strong></div>
            <div><span>成功率</span><strong>{finished.length ? percent((finished.length - failures) / finished.length) : "—"}</strong></div>
            <div><span>平均耗时</span><strong>{formatDuration(avgDuration)}</strong></div>
            <div><span>异常</span><strong className={failures ? "is-danger" : undefined}>{failures} / {degraded}</strong></div>
          </div>
          <Segmented
            aria-label="筛选最近执行"
            className="agent-pulse-filter"
            value={filter}
            onChange={(value) => setFilter(String(value))}
            options={PULSE_FILTERS.map((item) => ({ value: item.value, label: item.label }))}
          />
          {!visibleRows.length ? <AdminEmpty description="没有符合条件的执行回合" />
            : <div className="agent-pulse-list">{visibleRows.slice(0, 6).map((trace) => {
              const tone = traceTone(trace);
              return (
                <button type="button" key={trace.traceId} className="agent-pulse-item" onClick={() => onNavigate("debug", { "debug.trace": trace.traceId })}>
                  <span className="agent-feed-row">
                    <Tag color={tone.color}>{tone.label}</Tag>
                    <span className="agent-feed-main">{triggerSourceLabel(trace.triggerSource ?? trace.mode)}</span>
                    {trace.hasTool && <Tag className="agent-feed-flag">工具</Tag>}
                    {trace.hasMedia && <Tag className="agent-feed-flag">媒体</Tag>}
                    <span className="agent-feed-meta">{formatDuration(trace.durationMs)}</span>
                    <span className="agent-feed-time">{relativeTime(trace.startedAt)}</span>
                  </span>
                </button>
              );
            })}</div>}
          <Text type="secondary" className="agent-cockpit-footnote">Trace 只保存在当前进程内存，重启后清空；点一条可在调试台查看完整事件。</Text>
        </>}
    </Card>
  );
}

function HealthCard({
  groupId,
  data,
  onNavigate,
  onChanged,
}: {
  groupId: string;
  data: AgentDiagnostics;
  onNavigate: Navigate;
  onChanged: () => void;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [busy, setBusy] = useState<string | null>(null);
  const run = async (key: string, path: string, success: string): Promise<void> => {
    setBusy(key);
    try {
      await api(path, { method: "POST" });
      message.success(success);
      onChanged();
    } catch (error) {
      message.error((error as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const conversation = data.effective.shortConversation;
  return (
    <Card className="agent-cockpit-card" title="健康检查与快捷操作">
      {data.blockers.length === 0
        ? <Alert type="success" showIcon title="没有发现阻塞" description="触发条件、LLM 路由、主动额度和记忆治理状态均未发现明确异常。" />
        : <Space orientation="vertical" size="small" style={{ width: "100%" }}>
          {data.blockers.map((item) => (
            <Alert key={item.code} type={item.severity} showIcon title={item.title} description={item.detail} />
          ))}
        </Space>}
      <div className="agent-cockpit-actions">
        <Button icon={<SettingOutlined />} onClick={() => onNavigate("config")}>调整运行配置</Button>
        <Popconfirm
          title="立即整理本群记忆？"
          description={`待整理 ${data.memory.pendingMessages} 条消息，含 LLM 摘要，后台运行数十秒。`}
          onConfirm={() => run("compact", `/agent/groups/${groupId}/memories/compact`, "已开始整理记忆")}
        >
          <Button icon={<ThunderboltOutlined />} loading={busy === "compact" || data.memory.inFlight} disabled={!data.effective.enabled}>
            立即整理记忆
          </Button>
        </Popconfirm>
        <Button
          icon={<ClearOutlined />}
          disabled={!conversation.active}
          loading={busy === "conversation"}
          onClick={() => void run("conversation", `/agent/groups/${groupId}/conversation/close`, "已结束当前短会话")}
        >
          结束短会话
        </Button>
        {data.platform === "telegram"
          ? <Link to="/platform-status?platform=telegram">检查 Telegram 授权 ↗</Link>
          : <Button icon={<BugOutlined />} onClick={() => onNavigate("debug", { "debug.view": "lab" })}>模拟一轮对话</Button>}
        <Link to="/environment" className="agent-cockpit-link">检查 LLM Provider / 模型路由</Link>
      </div>
    </Card>
  );
}

function warmupLines(
  warmup: AgentDiagnostics["effective"]["warmup"],
  pipeline: AgentDiagnostics["pipeline"],
): string[] {
  const lines: string[] = [];
  if (pipeline?.warmupMaxUnanswered) {
    const quiet = pipeline.warmupQuietHours;
    lines.push(
      `连续 ${pipeline.warmupMaxUnanswered} 条没人接就停到有人说话`
        + (quiet ? ` · ${quiet[0]}–${quiet[1]} 点不暖场` : ""),
    );
  }
  if (warmup) {
    const state = warmup.unanswered > 0 ? `本段冷场已说 ${warmup.unanswered} 条没人接 · ` : "";
    lines.push(`${state}今日暖场 ${warmup.warmupsToday}/${warmup.dailyCap}`);
    if (!warmup.gate.allowed) {
      lines.push(`暖场门槛：${warmup.gate.reason}`);
    }
  }
  return lines;
}

function RhythmCard({ data }: { data: AgentDiagnostics }): React.JSX.Element {
  const effective = data.effective;
  const pipeline = data.pipeline;
  const telegram = data.platform === "telegram";
  const stage = (title: string, enabled: boolean, lines: string[]) => (
    <div className={`agent-rhythm-stage${enabled ? "" : " is-off"}`}>
      <div className="agent-rhythm-title">
        <span>{title}</span>
        <Tag color={enabled ? "magenta" : "default"}>{enabled ? "启用" : "关闭"}</Tag>
      </div>
      {lines.map((line) => <div key={line} className="agent-rhythm-line">{line}</div>)}
    </div>
  );
  const triggers = [
    effective.replyTriggerEnabled ? "提及或回复 Bot 可触发" : "仅提及 Bot 可触发，回复触发已关",
    effective.explicitWakeupEnabled ? "叫名字 / 唤醒词也会回应" : "叫名字不触发",
  ];
  return (
    <Card className="agent-cockpit-card" title="对话节奏" extra={<Text type="secondary">一条消息从进来到 Bot 开口的路径</Text>}>
      <div className="agent-rhythm">
        {stage("触发", effective.enabled, triggers)}
        {!telegram && stage("合批", effective.enabled, pipeline
          ? [
            `只 @ 不说话时等 ${pipeline.callContinuationSeconds}s 补正文`,
            `同一人 ${pipeline.coalesceWindowSeconds}s 内连发合并，最多 ${pipeline.maxCoalescedMessages} 条`,
            "回复前有人插话会自动引用触发消息",
          ]
          : ["同一成员连发会合并成一个回合"])}
        {stage("续聊", effective.shortConversation.enabled, pipeline
          ? [
            `单人接话静默 ${pipeline.conversationDirectQuietSeconds}s、多人 ${pipeline.conversationQuietSeconds}s 后评估`,
            `每段最多 ${pipeline.conversationMaxBotTurns} 回合、${Math.round(pipeline.conversationMaxSeconds / 60)} 分钟`,
          ]
          : ["Bot 回复后在同一话题里继续接话"])}
        {stage("主动", effective.proactiveEnabled, [
          ...telegram ? [] : [`安静 ${effective.idleThresholdMinutes ?? "—"} 分钟后考虑暖场，基础概率 ${percent(effective.proactiveProbability ?? 0)}`,
          ...warmupLines(effective.warmup, pipeline)],
          effective.proactiveActiveEnabled
            ? `最多回看 ${effective.proactiveActiveWindowMinutes ?? "—"} 分钟，每次停顿最多有 ${percent(effective.proactiveActiveProbability ?? 0)} 的机会评估插话`
            : "活跃插话已关闭",
          `冷却 ${effective.cooldownMinutes} 分钟 · 每日 ${effective.dailyLimit} 次`,
        ])}
      </div>
      {effective.activeTopic && <Text type="secondary" className="agent-cockpit-footnote">当前话题：{effective.activeTopic}</Text>}
    </Card>
  );
}

function CapabilityCard({ groupId, platform }: { groupId: string; platform: string }): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [refreshing, setRefreshing] = useState(false);
  const query = useApiQuery({
    queryKey: ["agent-capabilities", groupId],
    fetcher: (signal) => api<AgentCapabilities>(`/agent/groups/${groupId}/capabilities`, { signal }).then((r) => r.data),
    invalidation: { resources: ["agent_config"], scope: { groupId } },
  });
  const capabilities = query.data;
  const refresh = async (): Promise<void> => {
    setRefreshing(true);
    try {
      await api<AgentCapabilities>(`/agent/groups/${groupId}/capabilities/refresh`, { method: "POST" });
      query.reload();
    } catch (error) {
      message.error((error as Error).message);
    } finally {
      setRefreshing(false);
    }
  };
  if (platform === "telegram" || capabilities?.platform === "telegram") {
    const native = capabilities?.platform === "telegram" ? capabilities.native : null;
    return <Card className="agent-cockpit-card" title="Telegram 接入检查"
      extra={<Button size="small" icon={<ReloadOutlined />} onClick={query.reload} loading={query.refreshing}>重新检查</Button>}>
      {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} /> : !native ? <Spin /> : <>
        <div className="native-checks">{[
          ["Bot 在线", native.online], ["本群对话授权", native.authorized],
          ["账号映射", native.receivers > 0], ["上下文读取", native.context],
          ["记忆整理", native.memory], ["自然续聊", native.shortConversation],
          ["活跃时接话", native.interjection],
        ].map(([label, ready]) => <div key={String(label)}><span>{label}</span>
          <Tag color={ready ? "success" : "default"}>{ready ? "已就绪" : "未就绪"}</Tag></div>)}</div>
        <p>展示当前进程的平台授权。实际回复还要满足群总开关、成员权限和触发条件。</p>
        <Link to="/platform-status?platform=telegram">连接与能力开关 ↗</Link>
      </>}
    </Card>;
  }
  return (
    <Card
      className="agent-cockpit-card"
      title="OneBot 协议能力"
      extra={<Button size="small" icon={<ApiOutlined />} onClick={() => void refresh()} loading={refreshing}>重新探测</Button>}
    >
      {query.error
        ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
        : !capabilities
          ? <Spin />
          : <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
            <Space wrap>
              <Tag color={capabilities.offline ? "default" : capabilities.action.degraded ? "orange" : "green"}>
                {capabilities.offline ? "Bot 离线" : capabilities.action.degraded ? "探测降级" : `角色 ${capabilities.action.role || "unknown"}`}
              </Tag>
              <Text>Actions：{capabilities.action.actions.length}</Text>
              <Text>Segments：{capabilities.segments.filter((item) => item.exposed).length} 可暴露</Text>
              {capabilities.action.lastError && <Text type="danger">最近探测：{capabilities.action.lastError}</Text>}
            </Space>
            <Space wrap size={[4, 6]}>
              {capabilities.segments.map((item) => (
                <Tag
                  key={item.type}
                  color={item.forbidden ? "red" : item.runtimeUnsupported ? "orange" : item.exposed ? "green" : "default"}
                >
                  {item.type}{item.runtimeUnsupported ? ` · 降级 ${Math.ceil(item.retryAfterSeconds ?? 0)}s` : ""}
                </Tag>
              ))}
            </Space>
            {capabilities.segments.some((item) => item.runtimeUnsupported) && (
              <Alert
                type="warning"
                showIcon
                title="存在运行时降级能力"
                description={capabilities.segments
                  .filter((item) => item.runtimeUnsupported)
                  .map((item) => `${item.type}: ${item.lastFailureReason || "后端不兼容"}`)
                  .join("；")}
              />
            )}
          </Space>}
    </Card>
  );
}

function LlmRouteCard({ data }: { data: AgentDiagnostics }): React.JSX.Element {
  return (
    <Card
      className="agent-cockpit-card"
      title="LLM 实际路由"
      extra={data.llm.unconfiguredProviders.length > 0
        ? <Tag color="red">Provider 未配置</Tag>
        : <Tag color="green">路由可用</Tag>}
    >
      {!data.llm.routes.length ? <AdminEmpty description="暂无 LLM 路由" /> : data.llm.routes.map((route) => (
        <div key={route.task} className="agent-route">
          <Text strong>{LLM_TASK_LABELS[route.task] ?? route.task}</Text>
          <Tag>{route.profile}</Tag>
          <Tag color={route.configured ? "green" : "red"}>{route.configured ? "可用" : "不可用"}</Tag>
          <p>{route.provider} · {route.model || "未配置模型"} · thinking={String(route.thinking)}
            {route.reasoningEffort && route.reasoningEffort !== "auto" && ` · effort=${route.reasoningEffort}`}</p>
        </div>
      ))}
    </Card>
  );
}

// 驾驶舱：把“它在不在跑、跑得怎么样、为什么不说话、下一步做什么”放在同一屏。
export function AgentCockpit({
  groupId,
  groupLabel,
  phone,
  diagnosticsQuery,
  autoRefresh,
  onAutoRefreshChange,
  onNavigate,
}: {
  groupId: string;
  groupLabel: string;
  phone: boolean;
  diagnosticsQuery: ApiQuery<AgentDiagnostics>;
  autoRefresh: boolean;
  onAutoRefreshChange: (value: boolean) => void;
  onNavigate: Navigate;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [view, setView] = useState("activity");
  const data = diagnosticsQuery.data;
  if (!data) {
    return diagnosticsQuery.error
      ? <QueryErrorAlert error={diagnosticsQuery.error} onRetry={diagnosticsQuery.reload} />
      : <Spin />;
  }
  const score = healthScore(data);
  const copyReport = async (): Promise<void> => {
    try {
      await navigator.clipboard.writeText(diagnosticsReport(groupLabel, data));
      message.success("诊断报告已复制");
    } catch {
      message.error("浏览器不允许写入剪贴板");
    }
  };
  const telegram = data.platform === "telegram";
  const capability = { key: "capabilities", label: "平台连接", xl: telegram ? 24 : 12, content: <CapabilityCard groupId={groupId} platform={data.platform} /> };
  const cards: Array<{ key: string; label: string; xl: number; lg?: number; content: React.ReactNode }> = [
    ...(telegram ? [capability] : []),
    { key: "activity", label: "群聊活跃度", xl: 14, content: <ActivityCard groupId={groupId} onNavigate={onNavigate} phone={phone} /> },
    { key: "pulse", label: "最近执行", xl: 10, content: <PulseCard groupId={groupId} onNavigate={onNavigate} /> },
    { key: "health", label: "诊断与额度", xl: 10, content: <HealthCard groupId={groupId} data={data} onNavigate={onNavigate} onChanged={diagnosticsQuery.reload} /> },
    { key: "rhythm", label: "对话节奏", xl: 14, content: <RhythmCard data={data} /> },
    { key: "mood", label: "人设与心情", xl: 8, lg: 12, content: <PersonaMoodCard groupId={groupId} onNavigate={onNavigate} /> },
    { key: "memory", label: "记忆整理", xl: 8, lg: 12, content: <MemoryHealthCard data={data} onNavigate={onNavigate} /> },
    { key: "tools", label: "工具使用", xl: 8, content: <ToolUsageCard groupId={groupId} onNavigate={onNavigate} /> },
    ...(!telegram ? [capability] : []),
    { key: "routes", label: "模型路由", xl: telegram ? 24 : 12, content: <LlmRouteCard data={data} /> },
  ];
  return (
    <div className="agent-cockpit">
      {phone && <>
        <AgentStatusBar groupId={groupId} diagnosticsQuery={diagnosticsQuery} compact={view !== "health"} onNavigate={() => setView("health")} />
        <AgentViews views={cards.map((card) => [card.key, card.label])} value={view} onChange={setView} label="选择查看内容" />
      </>}
      {(!phone || view === "health") && <div className="agent-cockpit-toolbar">
        <div className={`agent-health-score is-${healthTone(score)}`} aria-label={`健康分 ${score}`}>
          <strong>{score}</strong>
          <span>健康分</span>
        </div>
        <Text type="secondary" className="agent-cockpit-updated">
          诊断更新于 {diagnosticsQuery.updatedAt ? formatTime(diagnosticsQuery.updatedAt).slice(11) : "—"}
        </Text>
        <div className="agent-cockpit-toolbar-actions">
          <label className="agent-cockpit-auto">
            <Switch size="small" checked={autoRefresh} onChange={onAutoRefreshChange} aria-label="自动刷新" />
            <span>自动刷新</span>
          </label>
          <Button size="small" icon={<ReloadOutlined />} onClick={diagnosticsQuery.reload} loading={diagnosticsQuery.refreshing}>刷新诊断</Button>
          <Button size="small" icon={<CopyOutlined />} onClick={() => void copyReport()}>复制诊断报告</Button>
        </div>
      </div>}
      {phone ? cards.find((card) => card.key === view)?.content : <Row gutter={[16, 16]}>
        {cards.map(({ key, content, xl, lg }) => <Col key={key} xs={24} lg={lg} xl={xl}>{content}</Col>)}
      </Row>}
    </div>
  );
}
