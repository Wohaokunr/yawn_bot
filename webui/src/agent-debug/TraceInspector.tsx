import {
  DiffOutlined,
  DownloadOutlined,
  EllipsisOutlined,
  FileMarkdownOutlined,
  LinkOutlined,
  PlayCircleOutlined,
  StarFilled,
  StarOutlined,
} from "@ant-design/icons";
import { App as AntApp, Button, Dropdown, Skeleton, Tabs, Tag, Tooltip, Typography } from "antd";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AuditTable } from "../agent-audit-table";
import { AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { PagedRows } from "../agent-workspace/PagedRows";
import { api } from "../api";
import { AdminEmpty, formatTime, QueryErrorAlert, useApiQuery } from "../shared";
import type { AgentAudit, AgentExecutionTrace, AgentExecutionTraceStats } from "../types";
import {
  agentDebugModeLabel,
  copyText,
  DebugRawBlock,
  TRACE_STATUS_META,
  traceOutcomeLabel,
  triggerSourceLabel,
} from "./debug-utils";
import { diagnoseTrace, downloadJson, traceKpis, traceMarkdown } from "./trace-analysis";
import { TracePromptsPanel } from "../agent-prompts/TracePromptsPanel";
import { TraceTimeline } from "./TraceTimeline";
import { PhaseBreakdownView, TraceDiagnosis, TraceKpiRow, TraceWaterfall } from "./TraceVisuals";
import type { ExecutionTracesState } from "./useExecutionTraces";

const { Text } = Typography;

export function TraceInspector({
  groupId,
  traces,
  stats,
  onReplay,
  onCompare,
}: {
  groupId: string;
  traces: ExecutionTracesState;
  stats: AgentExecutionTraceStats | null;
  onReplay?: (trace: AgentExecutionTrace) => void;
  onCompare: (traceId: string) => void;
}): React.JSX.Element {
  const trace = traces.selectedTrace;
  if (traces.detailError) return <section className="dbg-panel dbg-inspector"><QueryErrorAlert error={traces.detailError} onRetry={traces.reloadSelected} /></section>;
  if (!trace) {
    return <section className="dbg-panel dbg-inspector">
      {traces.detailLoading || (traces.selectedTraceId && !traces.detailError)
        ? <Skeleton active paragraph={{ rows: 10 }} />
        : <AdminEmpty description="从左侧选择一条 Trace 查看完整事件" />}
    </section>;
  }
  return <TraceDetail
    key={trace.traceId}
    groupId={groupId}
    trace={trace}
    stats={stats}
    loading={traces.detailLoading}
    starred={traces.starred.includes(trace.traceId)}
    onToggleStar={() => traces.toggleStar(trace.traceId)}
    onReplay={onReplay ? () => onReplay(trace) : undefined}
    onCompare={() => onCompare(trace.traceId)}
  />;
}

function TraceDetail({
  groupId,
  trace,
  stats,
  loading,
  starred,
  onToggleStar,
  onReplay,
  onCompare,
}: {
  groupId: string;
  trace: AgentExecutionTrace;
  stats: AgentExecutionTraceStats | null;
  loading: boolean;
  starred: boolean;
  onToggleStar: () => void;
  onReplay?: () => void;
  onCompare: () => void;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedEventId = searchParams.get("debug.event") ?? "";
  const phone = useAgentPhone();
  const [tab, setTab] = useState(phone && !selectedEventId ? "summary" : "timeline");
  const kpis = useMemo(() => traceKpis(trace), [trace]);
  const insights = useMemo(() => diagnoseTrace(trace), [trace]);
  const problems = insights.filter((item) => item.level === "error" || item.level === "warning").length;
  const status = TRACE_STATUS_META[trace.status] ?? { label: trace.status, color: "default" };
  const canReplay = Boolean(trace.messageId) || Boolean(trace.actorUserId);

  const selectEvent = (eventId: string): void => {
    const next = new URLSearchParams(searchParams);
    if (eventId) next.set("debug.event", eventId); else next.delete("debug.event");
    setSearchParams(next, { replace: true });
    if (eventId) setTab("timeline");
  };

  const copyLink = async (): Promise<void> => {
    const url = new URL(window.location.href);
    url.searchParams.set("tab", "debug");
    url.searchParams.set("debug.view", "trace");
    url.searchParams.set("debug.trace", trace.traceId);
    const ok = await copyText(url.toString());
    if (ok) message.success("已复制 Trace 链接"); else message.error("复制失败，请手动复制地址栏");
  };

  const copyMarkdown = async (): Promise<void> => {
    const ok = await copyText(traceMarkdown(trace, insights));
    if (ok) message.success("已复制 Markdown 诊断摘要"); else message.error("复制失败");
  };

  const exportActions = [
    { key: "url", label: "复制记录链接", icon: <LinkOutlined />, onClick: copyLink },
    { key: "markdown", label: "复制诊断摘要", icon: <FileMarkdownOutlined />, onClick: copyMarkdown },
    { key: "json", label: "下载 Trace JSON", icon: <DownloadOutlined />, onClick: () => downloadJson(`trace-${groupId}-${trace.traceId.slice(0, 12)}.json`, trace) },
  ];
  const summary = <>
    <header className="dbg-detail-head">
      <div className="dbg-detail-title">
        <div className="dbg-detail-tags">
          <Tag color={trace.source === "runtime" ? "magenta" : "blue"}>{trace.source === "runtime" ? "真实执行" : "调试执行"}</Tag>
          <Tag className="dbg-tag-soft">{agentDebugModeLabel(trace.mode)}</Tag>
          {trace.triggerSource && <Tag className="dbg-tag-soft">{triggerSourceLabel(trace.triggerSource)}</Tag>}
          <Tag color={status.color}>{status.label}</Tag>
          {trace.outcome && <Text type="secondary">{traceOutcomeLabel(trace.outcome)}</Text>}
        </div>
        <div className="dbg-detail-meta">
          <Text type="secondary">{formatTime(trace.startedAt)}</Text>
          {trace.actorUserId && <Text type="secondary">发言人 <Text code copyable>{trace.actorUserId}</Text></Text>}
          {trace.messageId && <Text type="secondary">消息 <Text code copyable>{trace.messageId}</Text></Text>}
          <Text type="secondary">Trace <Text code copyable={{ text: trace.traceId, tooltips: ["复制完整 ID", "已复制"] }}>{trace.traceId.slice(0, 12)}</Text></Text>
        </div>
      </div>
      <div className="dbg-detail-actions">
        <Tooltip title={starred ? "取消收藏" : "收藏这条 Trace"}>
          <Button aria-label={starred ? "取消收藏" : "收藏"} icon={starred ? <StarFilled className="dbg-star-on" /> : <StarOutlined />} onClick={onToggleStar} />
        </Tooltip>
        {onReplay && <Tooltip title={canReplay ? "把这条 Trace 的触发消息带进模拟实验室" : "这条 Trace 没有可回放的消息"}>
          <Button icon={<PlayCircleOutlined />} disabled={!canReplay} onClick={onReplay}>回放</Button>
        </Tooltip>}
        <Tooltip title="和另一条 Trace 并排对比">
          <Button icon={<DiffOutlined />} onClick={onCompare}>对比</Button>
        </Tooltip>
        {phone ? <Dropdown trigger={["click"]} menu={{ items: exportActions }}>
          <Button icon={<EllipsisOutlined />} aria-label="复制或下载" />
        </Dropdown> : exportActions.map(({ key, label, icon, onClick }) =>
          <Tooltip key={key} title={label}><Button aria-label={label} icon={icon} onClick={onClick} /></Tooltip>)}
      </div>
    </header>

    <TraceKpiRow kpis={kpis} />
    {!phone && <TraceDiagnosis insights={insights} onSelectEvent={selectEvent} compact />}
  </>;
  const items = [
    { key: "timeline", label: `时间线 ${trace.events.length}`, children: <TraceTimeline trace={trace} selectedEventId={selectedEventId} onSelectEvent={selectEvent} /> },
    { key: "waterfall", label: "瀑布图", children: <TraceWaterfall trace={trace} onSelectEvent={selectEvent} /> },
    { key: "phases", label: "阶段耗时", children: <PhaseBreakdownView trace={trace} stats={stats} /> },
    { key: "diagnosis", label: problems ? `诊断 ${problems}` : "诊断", children: <TraceDiagnosis insights={insights} onSelectEvent={selectEvent} /> },
    { key: "prompts", label: `完整提示词${trace.promptCount ? ` ${trace.promptCount}` : ""}`, children: <TracePromptsPanel simulation={!!onReplay} groupId={groupId} traceId={trace.traceId} /> },
    { key: "audits", label: "关联审计", children: <TraceAudits groupId={groupId} traceId={trace.traceId} /> },
    { key: "raw", label: "原始 JSON", children: <DebugRawBlock value={trace} /> },
  ];
  if (phone) return <>
    <AgentViews label="记录内容" value={tab} onChange={setTab}
      views={[["summary", "概览"], ...items.map(({ key, label }) => [key, label])]} />
    {tab === "summary" ? summary : items.find((item) => item.key === tab)?.children}
  </>;
  return <section className="dbg-panel dbg-inspector" aria-busy={loading}>
    {summary}
    <Tabs className="dbg-tabs" activeKey={tab === "summary" ? "timeline" : tab} onChange={setTab} items={items} />
  </section>;
}

function TraceAudits({ groupId, traceId }: { groupId: string; traceId: string }): React.JSX.Element {
  const query = useApiQuery({
    queryKey: ["agent-trace-audits", groupId, traceId],
    fetcher: (signal) => api<AgentAudit[]>(
      `/agent/groups/${groupId}/execution-traces/${encodeURIComponent(traceId)}/audits`,
      { signal },
    ).then((response) => response.data),
  });
  if (query.error) return <QueryErrorAlert error={query.error} onRetry={query.reload} />;
  if (query.loading && !query.data) return <Skeleton active paragraph={{ rows: 3 }} />;
  const rows = query.data ?? [];
  if (rows.length === 0) return <AdminEmpty description="这条 Trace 没有产生特权工具审计。只读工具和普通发送不会写审计。" />;
  return <PagedRows rows={rows}>{(page) => <AuditTable rows={page} />}</PagedRows>;

}
