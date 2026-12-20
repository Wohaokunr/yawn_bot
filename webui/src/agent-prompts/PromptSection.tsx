import { RightOutlined } from "@ant-design/icons";
import { Typography } from "antd";
import { useMemo } from "react";
import { collapseDiff, diffStats, lineDiff } from "../agent-debug/trace-analysis";
import type { PrivateSectionRow } from "../private-agent/private-api";
import { formatTime } from "../shared";
import { baseText, KIND_LABELS, modeLabel, SCOPE_LABELS, taskLabel, type PromptSectionRow } from "./prompt-meta";

export type Section = PromptSectionRow | PrivateSectionRow;

export function DiffView({ before, after }: { before: string; after: string }): React.JSX.Element {
  const lines = useMemo(() => lineDiff(before, after), [before, after]);
  const stats = diffStats(lines);
  if (!stats.added && !stats.removed) return <p>和默认内容一致</p>;
  return <div className="pst-diff">
    <span>增加 {stats.added} 行 · 移除 {stats.removed} 行</span>
    <pre>{collapseDiff(lines).map((line, index) => <span key={index} className={`pst-diff-${line.type}`}>
      {line.type === "skip" ? `… ${line.count} 行相同 …` : (line.type === "add" ? "+ " : line.type === "del" ? "− " : "  ") + line.text}
    </span>)}</pre>
  </div>;
}

export function SectionInfo({ row }: { row: Section }): React.JSX.Element {
  const uses = "tasks" in row ? row.tasks.map(taskLabel) : [...new Set(row.pipelines.map((item) => item.label))];
  return <div className="pst-info">
    <Typography.Text type="secondary" code copyable={{ text: row.id }}>{row.id}</Typography.Text>
    <span>{[KIND_LABELS[row.kind], row.layerLabel, row.when, ...uses].filter(Boolean).join(" · ")}</span>
    {row.description && <p>{row.description}</p>}
    {row.sample && <span>上次生成于 {formatTime(row.sample.lastSeenAt)} · 共 {row.sample.seen} 次
      {row.sample.truncated && ` · 样例只保留了前 ${Array.from(row.sample.text).length} 字`}</span>}
    {"userOverrideCount" in row && row.userOverrideCount > 0 && <span>{row.userOverrideCount} 人单独设置</span>}
  </div>;
}

export function PromptSection({ row, query, active, onOpen }: {
  row: Section; query: string; active: boolean; onOpen: () => void;
}): React.JSX.Element {
  const needle = query.trim().toLowerCase();
  const effective = row.effectiveText ?? "";
  const base = baseText(row);
  const showBase = !!needle && !effective.toLowerCase().includes(needle) && base.toLowerCase().includes(needle);
  const text = showBase ? base : effective;
  const at = needle ? text.toLowerCase().indexOf(needle) : -1;
  const source = SCOPE_LABELS[row.effectiveScope ?? ""];
  return <button type="button" className="pst-entry" data-active={active} onClick={onOpen}
    aria-label={`查看${row.editable ? "和编辑" : ""} ${row.title}`}>
    <span className="pst-open">
      <strong>{row.title}</strong>
      {row.safety && <span className="pst-safety-icon">安全</span>}
      {row.protocol && <span>输出协议</span>}
      {source && <b>{source}{modeLabel(row.effectiveMode)}</b>}
      <span className="pst-cost">≈ {row.effectiveTokens.toLocaleString()} tokens</span>
      <RightOutlined />
    </span>
    <span className="pst-excerpt">
      {showBase && <b>{row.defaultText == null ? "样例" : "默认"} · </b>}
      {at >= 0 ? <>{at > 30 && "…"}{text.slice(Math.max(0, at - 30), at)}
        <mark>{text.slice(at, at + needle.length)}</mark>{text.slice(at + needle.length, at + needle.length + 115)}</>
        : text.slice(0, 160) || (row.effectiveMode === "disable" ? "已删除，模型看不到这一段" : "还没有运行样例")}
    </span>
  </button>;
}
