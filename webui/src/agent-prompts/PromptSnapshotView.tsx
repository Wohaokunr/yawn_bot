import { CopyOutlined, DownloadOutlined, EditOutlined, MoreOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Descriptions, Dropdown, Select, Typography } from "antd";
import { useState } from "react";
import { PagedRows } from "../agent-workspace/PagedRows";
import { AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { AdminEmpty, formatTime } from "../shared";
import { CopyButton, copyText, debugJson } from "../agent-debug/debug-utils";
import { downloadJson, formatDuration } from "../agent-debug/trace-analysis";
import { PromptMessages } from "./PromptMessages";
import {
  curlCommand, OUTCOME_META, type PromptSnapshot, requestBody, sectionCoverage, snapshotAsText, snapshotLabel,
} from "./prompt-meta";

const { Text, Paragraph } = Typography;

function SnapshotTools({ snapshot, onOpenSection }: { snapshot: PromptSnapshot; onOpenSection: ((id: string) => void) | null }): React.JSX.Element {
  const [selected, setSelected] = useState(0);
  if (!snapshot.tools.length) return <AdminEmpty description="这次请求没有带工具" />;
  const tools = snapshot.tools.map((tool, index) => {
    const fn = (tool.function ?? tool) as { name?: string; description?: string; parameters?: unknown };
    return { ...fn, name: String(fn.name ?? `tool-${index}`) };
  });
  const tool = tools[selected] ?? tools[0];
  return <>
    <div className="ps-tool-label">
      <Select aria-label="选择工具" showSearch={{ optionFilterProp: "label" }} value={selected} onChange={setSelected}
        options={tools.map(({ name }, value) => ({ label: name, value }))} />
      {onOpenSection && <Button icon={<EditOutlined />} aria-label={`改 ${tool.name} 的描述`}
        onClick={() => onOpenSection((snapshot.pipeline ? "ptool." : "tool.") + tool.name)}>改描述</Button>}
    </div>
    <Paragraph className="ps-tool-desc">{tool.description || "没有描述"}</Paragraph>
    <pre className="agent-debug-raw">{debugJson(tool.parameters)}</pre>
  </>;
}

function SnapshotResponse({ snapshot }: { snapshot: PromptSnapshot }): React.JSX.Element {
  const response = snapshot.response;
  const [view, setView] = useState(response?.toolCalls.length && !response.content ? "calls" : "content");
  if (!response) {
    return <AdminEmpty description={snapshot.kind === "unsent" ? "调试“仅构建提示词”没有调用模型" : `没有拿到模型回复（${OUTCOME_META[snapshot.outcome]?.label ?? snapshot.outcome}）`} />;
  }
  return <div className="ps-response">
    <AgentViews label="回复内容" value={view} onChange={setView} views={[
      ["content", "正文"], ...(response.toolCalls.length ? [["calls", "工具调用"]] : []),
      ...(response.reasoning ? [["reasoning", "推理"]] : []), ["usage", "用量"],
    ]} />
    {view === "usage" && <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 4 }} items={[
      { key: "finish", label: "结束原因", children: response.finishReason ?? "—" },
      { key: "model", label: "服务商返回模型", children: response.model ?? "—" },
      { key: "prompt", label: "输入 Token", children: response.usage.prompt_tokens ?? "—" },
      { key: "completion", label: "输出 Token", children: response.usage.completion_tokens ?? "—" },
      { key: "cached", label: "缓存命中 Token", children: response.usage.cached_tokens ?? "—" },
      { key: "writes", label: "缓存写入 Token", children: response.usage.cache_write_tokens ?? "—" },
      { key: "reasoning", label: "推理 Token", children: response.usage.reasoning_tokens ?? "—" },
    ]} />}
    {(view === "reasoning" || view === "content") && <div>
      <div className="pst-section-head">
        <strong>{view === "reasoning" ? "推理" : snapshot.api === "decisions" ? "answers" : "assistant"}</strong>
        <span>{(view === "reasoning" ? response.reasoningChars : response.contentChars).toLocaleString()} 字符</span>
        <CopyButton text={view === "reasoning" ? response.reasoning ?? "" : response.content} label="复制回复正文" />
      </div>
      <pre className="agent-debug-prompt-content">{view === "reasoning" ? response.reasoning : response.content || "没有正文"}</pre>
    </div>}
    {view === "calls" && <>
      <Text strong>工具调用 {response.toolCalls.length}</Text>
      <PagedRows rows={response.toolCalls} phoneSize={1}>{(calls) => calls.map((call, index) => <div key={call.id || index} className="ps-call">
        <Text code>{call.name}</Text> <Text type="secondary">{call.id}</Text>
        <pre className="agent-debug-raw">{call.arguments}</pre>
      </div>)}</PagedRows>
    </>}
  </div>;
}

export function PromptSnapshotView({
  snapshots, emptyHint, filenamePrefix = "prompt", onOpenSection, newestFirst = false,
}: {
  snapshots: PromptSnapshot[];
  emptyHint?: React.ReactNode;
  filenamePrefix?: string;
  onOpenSection?: ((sectionId: string) => void) | null;
  newestFirst?: boolean;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const phone = useAgentPhone();
  const openSection = onOpenSection ?? null;
  const [selected, setSelected] = useState(snapshots[0]?.id);
  const [view, setView] = useState("messages");
  if (!snapshots.length) return <AdminEmpty description={emptyHint ?? "这次执行没有抓到模型请求"} />;
  const index = Math.max(0, snapshots.findIndex((item) => item.id === selected));
  const snapshot = snapshots[index];
  const older = newestFirst ? snapshots.slice(index + 1) : snapshots.slice(0, index).reverse();
  const previous = older.find((item) => item.task === snapshot.task && item.pipeline === snapshot.pipeline) ?? null;
  const outcome = OUTCOME_META[snapshot.outcome] ?? { label: snapshot.outcome, color: "default" };
  const coverage = sectionCoverage(snapshot);
  const copy = async (key: string) => {
    const text = key === "text" ? snapshotAsText(snapshot)
      : key === "curl" ? curlCommand(snapshot) : debugJson(requestBody(snapshot));
    if (await copyText(text)) message.success("已复制");
    else message.error("复制失败，请检查剪贴板权限");
  };

  return <div className="ps-view">
    {!phone && snapshots.length > 1 && <div className="ps-rounds" role="group" aria-label="选择模型请求">
      {snapshots.map((item) => <button key={item.id} type="button" aria-pressed={item.id === snapshot.id}
        className="ps-round" onClick={(event) => {
          setSelected(item.id);
          event.currentTarget.scrollIntoView?.({ block: "nearest", inline: "nearest" });
        }}>
        <span>{snapshotLabel(item)}</span>
        <small>{newestFirst ? formatTime(item.capturedAt) + " · " : ""}{item.totals.messages} 条 · {formatDuration(item.durationMs)}</small>
        {item.outcome !== "success" && <em>{OUTCOME_META[item.outcome]?.label ?? item.outcome}</em>}
      </button>)}
    </div>}
    <header className="ps-head">
      {phone && snapshots.length > 1 ? <select className="ps-request-picker" aria-label="选择模型请求"
        value={snapshot.id} onChange={(event) => setSelected(event.target.value)}>
        {snapshots.map((item, i) => <option key={item.id} value={item.id}>
          {i + 1}. {snapshotLabel(item)}
          {newestFirst && item.capturedAt ? ` · ${formatTime(item.capturedAt).slice(-8)}` : ""}
          {item.outcome !== "success" ? `（${OUTCOME_META[item.outcome]?.label ?? item.outcome}）` : ""}
        </option>)}
      </select> : <div className="ps-summary">
        <strong>{snapshot.model || snapshotLabel(snapshot)}</strong>
        <span>{outcome.label} · {formatDuration(snapshot.durationMs)}</span>
      </div>}
      <Dropdown trigger={["click"]} menu={{ items: [
        { key: "text", icon: <CopyOutlined />, label: "复制纯文本" }, { key: "json", label: "复制请求体 JSON" },
        { key: "curl", label: "复制 curl 命令（不含密钥）" },
        { key: "download", icon: <DownloadOutlined />, label: "下载这次请求 JSON" },
      ], onClick: ({ key }) => key === "download"
        ? downloadJson(`${filenamePrefix}-${snapshot.task}-${snapshot.id}.json`, snapshot) : void copy(key) }}>
        <Button type="text" aria-label="复制或下载请求" icon={<MoreOutlined />} />
      </Dropdown>
    </header>
    {snapshot.truncated && <Alert type="warning" showIcon title={`快照截去 ${snapshot.omittedChars.toLocaleString()} 字符，实际请求未截断`} />}
    <div className="ps-tabs" role="group" aria-label="请求内容">
      {[
        ["messages", "消息"], ["response", "回复"], ["tools", "工具"], ["params", "参数"], ["raw", "JSON"],
      ].map(([key, label]) => <button type="button" key={key} aria-pressed={view === key} onClick={() => setView(key)}>{label}</button>)}
    </div>
    <div hidden={view !== "messages"}>
      <PromptMessages snapshot={snapshot} previous={previous} onOpen={openSection} />
    </div>
    {view === "tools" && <SnapshotTools key={snapshot.id} snapshot={snapshot} onOpenSection={openSection} />}
    {view === "params" && <Descriptions size="small" bordered column={1} items={[
      { key: "counts", label: "消息", children: `${snapshot.messages.length} 条 · ${snapshot.totals.chars.toLocaleString()} 字符 · 约 ${snapshot.totals.tokens.toLocaleString()} tokens` },
      { key: "tools", label: "工具", children: `${snapshot.tools.length} 个 · 约 ${snapshot.totals.toolsTokens.toLocaleString()} tokens` },
      { key: "provider", label: "服务", children: [snapshot.provider, snapshot.profile, snapshot.api].filter(Boolean).join(" / ") || "—" },
      ...(snapshot.persona ? [{ key: "persona", label: "人设", children: [snapshot.persona.name, snapshot.persona.label].filter(Boolean).join(" · ") }] : []),
      { key: "sections", label: "标注", children: `覆盖 ${Math.round(coverage.ratio * 100)}% · 已脱敏 ${snapshot.redactions} 处` },
      { key: "usage", label: "计费输入", children: snapshot.response?.usage.prompt_tokens ?? "—" },
      { key: "task", label: "任务", children: <Text code>{snapshot.task}</Text> },
      { key: "model", label: "模型", children: snapshot.model ?? "—" },
      { key: "result", label: "结果", children: `${outcome.label} · ${formatDuration(snapshot.durationMs)}` },
      { key: "timeout", label: "超时", children: snapshot.timeoutSeconds != null ? `${snapshot.timeoutSeconds} 秒` : "—" },
      ...Object.entries(snapshot.params).map(([key, value]) => ({ key, label: key, children: <Text code>{typeof value === "string" ? value : JSON.stringify(value)}</Text> })),
      { key: "captured", label: "抓取时间", children: snapshot.capturedAt },
    ]} />}
    {view === "response" && <SnapshotResponse key={snapshot.id} snapshot={snapshot} />}
    {view === "raw" && <pre className="agent-debug-raw">{debugJson(requestBody(snapshot))}</pre>}
  </div>;
}
