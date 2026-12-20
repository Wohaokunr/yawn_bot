import {
  ApiOutlined, ArrowRightOutlined, BellOutlined, ClockCircleOutlined, CloudServerOutlined, CodeOutlined,
  MessageOutlined, QqOutlined, ReloadOutlined, SendOutlined, TeamOutlined, UserOutlined,
} from "@ant-design/icons";
import { Alert, Button, Drawer, Empty, Pagination, Segmented, Spin, Tag } from "antd";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ActivityChart, hourlyActivity, hourLabel } from "./activity-chart";
import { auditOutcomeLabel } from "./agent-meta";
import { api } from "./api";
import { formatTime, QueryErrorAlert, useApiQuery } from "./shared";
import { Signal } from "./station";
import type { Overview, PlatformActivity, PlatformStatus } from "./types";
import { platformName, platformScope, scopeLink } from "./workspace";
import "./overview.css";

export function formatUptime(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) return `${days} 天 ${hours} 小时`;
  if (hours > 0) return `${hours} 小时 ${minutes} 分`;
  if (minutes > 0) return `${minutes} 分 ${secs} 秒`;
  return `${secs} 秒`;
}

export function formatRate(rate: number | null): string {
  if (rate === null) return "—";
  return `${(rate * 100).toFixed(1)}%`;
}

export function formatLatency(ms: number | null): string {
  if (ms === null) return "—";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export const AI_OUTCOME_META: Record<string, { label: string; color: string }> = {
  success: { label: "成功", color: "green" },
  error: { label: "请求错误", color: "red" },
  timeout: { label: "超时", color: "red" },
  empty: { label: "空回复", color: "orange" },
  not_configured: { label: "未配置密钥", color: "default" },
  cancelled: { label: "已取消", color: "default" },
  unsupported_multimodal: { label: "不支持的多模态", color: "orange" },
};

export function aiOutcomeMeta(outcome: string): { label: string; color: string } {
  return AI_OUTCOME_META[outcome] ?? { label: outcome, color: "default" };
}

const FANQIE_STATUS_LABELS: Record<string, string> = {
  queued: "排队",
  running: "进行",
  failed: "失败",
  completed: "完成",
  cancelled: "已取消",
};

export function fanqieSummary(byStatus: Record<string, number>): string {
  const parts = Object.entries(FANQIE_STATUS_LABELS)
    .filter(([status]) => byStatus[status] !== undefined)
    .map(([status, label]) => `${label} ${byStatus[status]}`);
  return parts.length > 0 ? parts.join(" · ") : "暂无任务";
}

export interface OverviewIssue {
  key: string;
  severity: "error" | "warning" | "info";
  title: string;
  description: string;
  to: string;
}

export function buildOverviewIssues(data: Overview): OverviewIssue[] {
  const issues: OverviewIssue[] = [];
  const { stats } = data;
  const offline = data.platforms.filter((row) => data.activePlatforms.some((key) => key === row.platform) && !row.online);
  if (offline.length > 0) {
    issues.push({
      key: "bot-offline",
      severity: "error",
      title: offline.map((row) => platformName(row.platform)).join("、") + " 未连接",
      description: "请检查平台凭据和连接方式。离线平台暂时无法收发消息。",
      to: scopeLink("/platform-status", offline[0].platform),
    });
  }
  const brokenPlugins = data.plugins.filter((plugin) => plugin.state === "failed" ||
    (plugin.state === "missing" && !["yawn_werewolf", "yawn_rpg"].includes(plugin.id ?? "")));
  if (brokenPlugins.length > 0) {
    issues.push({
      key: "plugins",
      severity: brokenPlugins.some((plugin) => plugin.state === "failed") ? "error" : "warning",
      title: `${brokenPlugins.length} 个插件未正常加载`,
      description: brokenPlugins.map((plugin) => `${plugin.name}: ${plugin.state}`).join("；"),
      to: "#plugin-status",
    });
  }
  const activeAiFailures = stats.ai.health.filter((item) => item.consecutiveFailures > 0);
  const aiFailures = activeAiFailures.reduce((sum, item) => sum + item.consecutiveFailures, 0);
  if (aiFailures > 0) {
    const detail = activeAiFailures
      .map((item) => `${item.operation} ${aiOutcomeMeta(item.lastFailureOutcome ?? "error").label} ×${item.consecutiveFailures}`)
      .join("；");
    issues.push({
      key: "ai-failures",
      severity: "warning",
      title: `AI 请求连续异常 ${aiFailures} 次`,
      description: `${detail}。历史累计失败仍保留在 AI 服务健康统计中；当前连续失败会在下一次成功请求后自动消警。`,
      to: "/environment",
    });
  }
  if (stats.llm.unconfiguredProviders.length > 0) {
    issues.push({
      key: "llm-provider",
      severity: "error",
      title: "LLM Provider 未完整配置",
      description: `缺少可用密钥或模型：${stats.llm.unconfiguredProviders.join("、")}`,
      to: "/environment",
    });
  }
  if (stats.memory.failingGroups > 0 || stats.memory.rebuildRequired > 0) {
    const recent = stats.memory.recentError;
    issues.push({
      key: "memory",
      severity: stats.memory.failingGroups > 0 ? "error" : "warning",
      title: `记忆治理异常 ${stats.memory.failingGroups + stats.memory.rebuildRequired} 群`,
      description: recent?.error ?? "存在连续整理失败或待重建的群记忆。",
      to: recent ? `/agent/${recent.groupId}?tab=memories` : "/groups",
    });
  }
  if (stats.jobs.reminderErrors > 0) {
    issues.push({
      key: "reminders",
      severity: "warning",
      title: `提醒任务异常 ${stats.jobs.reminderErrors} 个`,
      description: "存在提醒任务执行错误，建议核对运行配置和相关任务状态。",
      to: "/schedules",
    });
  }
  return issues;
}

function PlatformTile({ row, data }: { row: PlatformStatus; data: Overview }) {
  const name = platformName(row.platform);
  const count = data.platformCounts[row.platform];
  return <Link className={"platform-tile " + row.platform} to={scopeLink("/platform-status", row.platform)}>
    <span className="platform-icon">{row.platform === "qq" ? <QqOutlined /> : row.platform === "telegram" ? <SendOutlined /> : <ApiOutlined />}</span>
    <div><strong>{name}</strong><small>{row.bots.length} 个在线账号 · {count?.groups ?? 0} 个群</small></div>
    <span className={row.online ? "status-ok" : "status-off"}>{row.online ? "在线" : row.enabled ? "离线" : "待配置"}</span>
  </Link>;
}

const gameNames = { werewolf: "狼人杀", rpg: "跑团" };
const pluginStates = { loaded: "运行中", failed: "加载失败", disabled: "已停用", missing: "未安装" };

function Operations({ data, issues }: { data: Overview; issues: OverviewIssue[] }) {
  const { ai, memory, jobs, games, llm } = data.stats;
  const qq = data.activePlatforms.includes("qq");
  const live = (Object.keys(gameNames) as (keyof typeof gameNames)[]).filter((game) => qq && games.live[game].available);
  return <>
    <div className="subsection-title"><h2>服务与任务</h2><small>全局状态 · 自本次启动起</small></div>
    {issues.length > 0 && <div className="station-box service-issues">
      {issues.map((issue) => <Link key={issue.key} to={issue.to} className={"issue " + issue.severity}
        onClick={issue.to.startsWith("#") ? (e) => {
          e.preventDefault();
          document.querySelector(issue.to)?.scrollIntoView({ block: "center" });
        } : undefined}><BellOutlined /><div><strong>{issue.title}</strong><small>{issue.description}</small></div><ArrowRightOutlined /></Link>)}
    </div>}
    <div className="service-grid">
      <section className="station-box">
        <header><h2>AI 服务</h2><Link to="/environment">模型设置 <ArrowRightOutlined /></Link></header>
        <div className="stat-pair">
          <div><small>请求成功率</small><strong>{formatRate(ai.successRate)}</strong></div>
          <div><small>平均延迟</small><strong>{formatLatency(ai.avgDurationMs)}</strong></div>
        </div>
        <dl>
          <div><dt>总计 / 成功 / 失败</dt><dd>{ai.requestsTotal} / {ai.success} / {ai.failed}</dd></div>
          <div><dt>P95 延迟</dt><dd>{formatLatency(ai.p95DurationMs)}</dd></div>
          <div><dt>降级次数</dt><dd>{ai.degradations}</dd></div>
        </dl>
        {ai.byOutcome.filter((item) => item.outcome !== "success").map((item) =>
          <Tag key={item.outcome} color={aiOutcomeMeta(item.outcome).color}>{aiOutcomeMeta(item.outcome).label} {item.count}</Tag>)}
        {llm.routes.length > 0 && <details><summary>{llm.routes.length} 条模型路由</summary>
          {llm.routes.map((row) => <div className="route-line" key={row.task}><strong>{row.task}</strong><small>{row.provider} · {row.model || "未配置"}</small></div>)}</details>}
      </section>
      <section className="station-box" id="jobs-status">
        <header><h2>记忆与任务</h2><Link to="/schedules">调度 <ArrowRightOutlined /></Link></header>
        <dl>
          <div><dt>记忆整理中</dt><dd>{memory.compactingGroups} 群</dd></div>
          <div><dt>待重建 / 连续失败</dt><dd>{memory.rebuildRequired} / {memory.failingGroups} 群</dd></div>
          <div><dt>异常提醒</dt><dd>{jobs.reminderErrors} 个</dd></div>
          {jobs.fanqie.available && <div><dt><Link to="/fanqie?tab=jobs">番茄任务</Link></dt><dd>{fanqieSummary(jobs.fanqie.byStatus)}</dd></div>}
          {live.map((id) => <div key={id}><dt><Link to={"/games?tab=" + id}>{gameNames[id]}</Link></dt>
            <dd>{games.live[id].count} 局进行中 · 今日完局 {games.endedToday[id] ?? "—"}</dd></div>)}
        </dl>
        {memory.recentError && <Link className="memory-error" to={`/agent/${memory.recentError.groupId}?tab=memories`}>
          最近整理异常 · {formatTime(memory.recentError.at)}<small>{memory.recentError.error}</small></Link>}
      </section>
      <section className="station-box" id="plugin-status">
        <header><h2>插件状态</h2>{qq && <Link to="/games">游戏中心 <ArrowRightOutlined /></Link>}</header>
        <dl>{data.plugins.filter((plugin) => qq || !["yawn_rpg", "yawn_werewolf"].includes(plugin.id ?? "")).map((plugin) =>
          <div key={plugin.id ?? plugin.name}><dt>{plugin.name}</dt>
            <dd className={plugin.state === "loaded" ? "status-ok" : plugin.state === "failed" ? "status-off" : ""}>{pluginStates[plugin.state]}</dd>
          </div>)}</dl>
      </section>
    </div>
  </>;
}

type GroupActivity = { groupId: string; groupName: string | null; platform: string; members: number; bot: number };

function HourGroups({ hour, scope }: { hour: string; scope: string }) {
  const [page, setPage] = useState(1);
  const query = useApiQuery({
    queryKey: ["hour-groups", hour, scope, page],
    fetcher: (signal) => {
      const params = new URLSearchParams({ hour, page: String(page) });
      if (scope) params.set("platform", scope);
      return api<GroupActivity[]>("/agent/activity?" + params, { signal });
    },
    invalidation: { resources: ["agent_member_data", "agent_group_data"] },
  });
  if (query.error) return <QueryErrorAlert error={query.error} onRetry={query.reload} />;
  if (!query.data) return <Spin />;
  const { data: rows, meta } = query.data;
  if (!rows.length) return <Empty description="此时段已无可读消息" />;
  const peak = rows[0].members + rows[0].bot;
  return <Spin spinning={query.loading}>
    <div className="hour-groups">
      <p>北京时间 · 共 {meta.total} 个群有可读消息</p>
      {rows.map((row) => <Link key={row.groupId} to={scopeLink(`/agent/${row.groupId}?tab=messages&messages.hour=${encodeURIComponent(hour)}`, scope)}>
        <strong>{row.groupName || row.groupId}</strong><ArrowRightOutlined />
        <small>{platformName(row.platform)} · 成员 {row.members} 条 · Bot {row.bot} 条</small>
        <span><i style={{ width: (row.members / peak * 100) + "%" }} /><i style={{ width: (row.bot / peak * 100) + "%" }} /></span>
      </Link>)}
      <Pagination size="small" current={page} total={meta.total} pageSize={12} onChange={setPage} hideOnSinglePage showSizeChanger={false} />
    </div>
  </Spin>;
}

function Dashboard({ data, refresh, refreshing }: { data: Overview; refresh: () => void; refreshing: boolean }) {
  const [params, setParams] = useSearchParams();
  const platforms = data.activePlatforms;
  const scope = platformScope(platforms, params.get("platform"));
  const active = scope ? [scope] : platforms;
  const hour = params.get("hour");
  const openHour = (value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set("hour", value);
    else next.delete("hour");
    setParams(next, { replace: !value });
  };
  const { stats } = data;
  const total = (field: keyof Overview["counts"]) => active.reduce((sum, key) => sum + (data.platformCounts[key]?.[field] ?? 0), 0);
  const activity = (field: keyof PlatformActivity) => active.reduce((sum, key) => sum + (stats.activity.byPlatform[key]?.[field] ?? 0), 0);
  const rows = data.platforms.filter((row) => platforms.some((p) => p === row.platform) || !["qq","telegram"].includes(row.platform));
  const groups = total("groups");
  const users = total("users");
  const enabled = total("enabledAgents");
  const actions = data.recentAgentActions.filter((row) => !row.platform || active.some((key) => key === row.platform)).slice(0, 5);
  const issues = buildOverviewIssues(data);
  const metrics = [
    { label: "群消息", value: activity("messages24h"), note: "过去 24 小时", icon: <MessageOutlined />, path: "/groups?groups.active=24h" },
    { label: "活跃群组", value: activity("activeGroups24h"), note: `共 ${groups} 个群`, icon: <TeamOutlined />, path: "/groups" },
    { label: "用户", value: users, note: "查看用户档案", icon: <UserOutlined />, path: "/users" },
    { label: "群 Agent", value: enabled, note: `${activity("agentResponseGroups24h")} 个群在 24 小时内有回复`, icon: <ApiOutlined />, path: "/groups?groups.agent=on" },
  ];
  return <div className="dashboard">
    <div className="console-grid">
      <section className="station-hero">
        <span className="station-kicker"><Signal /> YAWNBOT &nbsp; / &nbsp; ON AIR</span>
        <h1>运行概览<span>.</span></h1>
        <div className="hero-uptime"><ClockCircleOutlined /> 已运行 {formatUptime(stats.uptime.uptimeSeconds)}</div>
        <div className="hero-controls">
          <Button icon={<ReloadOutlined />} loading={refreshing} onClick={refresh} aria-label="刷新概览">刷新</Button>
          <button type="button" onClick={() => document.getElementById("services")?.scrollIntoView({ block: "start" })}>
            {issues.length > 0 ? `${issues.length} 项待处理` : "服务正常"} <ArrowRightOutlined /></button>
        </div>
      </section>
      <section className="station-box platform-readout">
        <header><h2>平台连接</h2><Link to="/platform-status">管理 <ArrowRightOutlined /></Link></header>
        {rows.map((row) => <PlatformTile key={row.platform} row={row} data={data} />)}
        {rows.length === 1 && <Link className="secondary-link" to="/platform-status?manage=1">管理平台接入 <ArrowRightOutlined /></Link>}
        <small className="snapshot-at">北京时间 {data.generatedAt.slice(11, 19)} 更新</small>
      </section>
    </div>
    <div className="subsection-title">
      <h2>互动动态</h2>
      {platforms.length > 1 ? <Segmented aria-label="切换统计平台" value={scope} onChange={(value) => setParams(value ? { platform: String(value) } : {})}
        options={[{ label: "全部", value: "" }, ...platforms.map((key) => ({ value: key, label: platformName(key) }))]} />
        : <small>{platformName(platforms[0])}</small>}
    </div>
    <div className="station-box metric-ribbon">
      {metrics.map((m) => <Link key={m.label} to={scopeLink(m.path, scope)}>
        <span>{m.icon} {m.label}</span><strong key={scope}>{m.value.toLocaleString()}</strong><small>{m.note}</small>
        <ArrowRightOutlined />
      </Link>)}
    </div>
    <div className="console-grid">
      <ActivityChart data={hourlyActivity(stats.activity, active)} openHour={openHour} />
      <Drawer open={!!hour} title={hour && hourLabel(hour) + " · 分群消息"} onClose={() => openHour("")} destroyOnHidden>
        {hour && <HourGroups key={hour} hour={hour} scope={scope} />}
      </Drawer>
      <section className="station-box agent-events">
        <header><h2>近期 Agent 操作</h2><Link to={scopeLink("/audits?tab=agent", scope)}>全部记录 <ArrowRightOutlined /></Link></header>
        {actions.length === 0 && <p>暂无最近的工具调用。</p>}
        {actions.map((item) => <Link className="agent-event" key={item.id} to={scopeLink(`/agent/${item.groupId}?tab=audit`, scope)}>
          <div><b>{item.groupName || "群 " + item.groupId}</b><small>{item.toolName}</small></div>
          <div><time>{item.createdAt.slice(11, 16)}</time><small>{auditOutcomeLabel(item)}</small></div>
        </Link>)}
        <div className="events-counts">今日主动消息 {activity("proactiveToday")} · 管理调用 {activity("adminToolToday")}</div>
      </section>
    </div>
    <div className="station-quick" id="services">
      <Link to="/sandbox"><CodeOutlined />虚拟电脑</Link><Link to={scopeLink("/schedules", scope)}><ClockCircleOutlined />定时任务</Link>
      <Link to="/web-search"><CloudServerOutlined />网页搜索</Link><Link to={scopeLink("/guest-access", scope)}><UserOutlined />访客访问</Link>
    </div>
    <Operations data={data} issues={issues} />
  </div>;
}

export function OverviewPage(): React.JSX.Element {
  const [data, setData] = useState<Overview>();
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const request = useRef<AbortController | null>(null);
  function load() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setRefreshing(true);
    api<Overview>("/overview", { signal: controller.signal }).then((result) => {
      if (controller.signal.aborted) return;
      setData(result.data);
      setError("");
    }).catch(() => {
      if (!controller.signal.aborted) setError("概览暂时不可用，请检查连接。");
    }).finally(() => {
      if (!controller.signal.aborted) setRefreshing(false);
    });
  }
  useEffect(() => {
    const update = (event: Event) => {
      request.current?.abort();
      setRefreshing(false);
      setData((event as CustomEvent<Overview>).detail);
      setError("");
    };
    window.addEventListener("yawnbot-overview", update);
    load();
    return () => {
      request.current?.abort();
      window.removeEventListener("yawnbot-overview", update);
    };
  }, []);
  return <>
    {error && <Alert type="error" className="section-alert" title={error} action={<Button onClick={load}>重试</Button>} />}
    {data ? <Dashboard data={data} refresh={load} refreshing={refreshing} /> : !error && <div className="route-loading"><Spin /></div>}
  </>;
}
