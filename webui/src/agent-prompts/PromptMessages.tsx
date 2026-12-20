import { DownOutlined, EditOutlined, FilterOutlined, LeftOutlined, RightOutlined, SearchOutlined, UpOutlined } from "@ant-design/icons";
import { Button, Checkbox, Input, Select, Tooltip } from "antd";
import { Fragment, useLayoutEffect, useMemo, useRef, useState } from "react";
import { AgentSheet, useAgentPhone } from "../agent-workspace/AgentSheet";
import { CopyButton, debugJson } from "../agent-debug/debug-utils";
import {
  messageMedia, messageRole, messageText, modeLabel, newMessageIndexes, SCOPE_LABELS,
  segmentText, spansByMessage, type PromptSnapshot, type PromptSpan,
} from "./prompt-meta";

const ROLES: Record<string, string> = {
  system: "系统", developer: "开发者", user: "用户", assistant: "回复", tool: "工具",
  function_call: "调用", function_call_output: "结果", reasoning: "推理",
};
type OpenSection = ((id: string) => void) | null;
type Hit = { start: number; end: number; number: number };

type Transcript = Pick<PromptSnapshot, "id" | "task" | "messages" | "messageStats" | "sections">;

function matches(snapshot: Transcript, needle: string, role: string, changed: Set<number> | null) {
  let count = 0;
  const pattern = needle && new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
  const find = (value: string): Hit[] => pattern ? Array.from(value.matchAll(pattern), (m) => ({
    start: m.index, end: m.index + m[0].length, number: ++count,
  })) : [];
  const rows = snapshot.messages.flatMap((message, index) => {
    if ((role && role !== messageRole(message)) || (changed && !changed.has(index))) return [];
    const text = messageText(message);
    const calls = message.tool_calls?.length ? debugJson(message.tool_calls) : "";
    const hits = find(text);
    const callHits = find(calls);
    return needle && !hits.length && !callHits.length ? [] : [{ index, message, text, calls, hits, callHits }];
  });
  return { rows, count };
}

function highlight(text: string, hits: Hit[], active: number, offset = 0): React.ReactNode {
  if (!hits.length) return text;
  const parts: React.ReactNode[] = [];
  let cursor = 0;
  // 极短的查询可能有几万次匹配。计数和导航覆盖全部，控制同时高亮的 DOM 数量。
  const visible = hits.length > 400 ? hits.filter((hit) => Math.abs(hit.number - active) < 100) : hits;
  for (const hit of visible) {
    const start = Math.max(0, hit.start - offset);
    const end = Math.min(text.length, hit.end - offset);
    if (start >= end) continue;
    parts.push(text.slice(cursor, start), <mark key={hit.number} data-hit={hit.number}
      aria-current={active === hit.number}>{text.slice(start, end)}</mark>);
    cursor = end;
  }
  return [...parts, text.slice(cursor)];
}

function MessageBody({ text, spans, hits, active, onOpen, onPick, selected }: {
  text: string; spans?: PromptSpan[]; hits: Hit[]; active: number; onOpen: OpenSection;
  onPick?: (span: PromptSpan) => void; selected?: PromptSpan;
}): React.JSX.Element {
  const segments = useMemo(() => spans?.length ? segmentText(text, spans) : [], [text, spans]);
  if (!segments.length) return <>{highlight(text, hits, active)}</>;
  let offset = 0;
  return <>{segments.map(({ text: part, span }, i) => {
    const content = highlight(part, hits, active, offset);
    offset += part.length;
    if (!span) return <Fragment key={i}>{content}</Fragment>;
    const changed = span.mode && span.mode !== "default";
    const title = span.title || span.sectionId;
    const editable = !!onOpen && span.editable !== false;
    return <Tooltip key={i} trigger={onPick ? [] : ["hover", "focus"]} title={[title, changed && (SCOPE_LABELS[span.scope ?? ""] ?? "") + modeLabel(span.mode),
      editable && "点击编辑"].filter(Boolean).join(" · ")}>
      <span data-section={span.sectionId} data-selected={selected === span} className={`ps-seg${changed ? " is-modified" : ""}${span.safety ? " is-safety" : ""}`}
        role={editable ? "button" : undefined} tabIndex={editable ? 0 : -1}
        onClick={() => {
          if (!editable || window.getSelection()?.toString()) return;
          if (onPick) onPick(span);
          else onOpen(span.sectionId);
        }}
        onKeyDown={(event) => {
          if (editable && (event.key === "Enter" || event.key === " ")) {
            event.preventDefault();
            onOpen(span.sectionId);
          }
        }}>{content}</span>
    </Tooltip>;
  })}</>;
}

export function PromptMessages({ snapshot, previous, onOpen }: {
  snapshot: Transcript; previous: Transcript | null; onOpen: OpenSection;
}): React.JSX.Element {
  const [query, setQuery] = useState("");
  const [options, setOptions] = useState(false);
  const [filter, setFilter] = useState("");
  const [wrap, setWrap] = useState(true);
  const [sections, setSections] = useState(true);
  const [onlyNew, setOnlyNew] = useState(false);
  const phone = useAgentPhone();
  const [reading, setReading] = useState({ id: snapshot.id, index: 0 });
  const [cursor, setCursor] = useState(0);
  const [target, setTarget] = useState("");
  const list = useRef<HTMLOListElement>(null);
  const spanMap = useMemo(() => spansByMessage(snapshot.sections), [snapshot.sections]);
  const added = useMemo(() => newMessageIndexes(previous, snapshot), [previous, snapshot]);
  const roles = [...new Set(snapshot.messages.map(messageRole))];
  const role = roles.includes(filter) ? filter : "";
  const needle = query.trim();
  const changed = onlyNew && previous ? added : null;
  const { rows, count } = useMemo(() => matches(snapshot, needle, role, changed), [snapshot, needle, role, changed]);
  const active = count ? Math.min(cursor || 1, count) : 0;
  const index = reading.id === snapshot.id ? reading.index : 0;
  const current = Math.max(0, rows.findIndex((row) => active
    ? (row.callHits.at(-1) ?? row.hits.at(-1))!.number >= active : row.index === index));
  const selectMessage = (at: number) => {
    setReading({ id: snapshot.id, index: at });
    setTarget("");
    if (list.current) list.current.scrollTop = 0;
  };
  useLayoutEffect(() => {
    const container = list.current;
    const hit = container?.querySelector<HTMLElement>(`[data-hit="${active}"]`);
    if (!container || !hit) return;
    const rect = hit.getBoundingClientRect();
    container.scrollTop += rect.top - container.getBoundingClientRect().top - container.clientHeight * 0.4;
    const line = hit.closest("pre");
    if (line && !wrap) line.scrollLeft += rect.left - line.getBoundingClientRect().left - 20;
  }, [snapshot, active, needle, changed, role, sections, wrap, phone]);
  const locate = (number: number) => {
    if (!count) return;
    const next = ((number - 1 + count) % count) + 1;
    setCursor(next);
  };
  const clear = () => { setQuery(""); setFilter(""); setOnlyNew(false); setCursor(0); selectMessage(0); };
  const jump = (section: string) => {
    const span = snapshot.sections[Number(section)];
    if (!span) return;
    clear();
    setSections(true);
    setTarget(snapshot.id + ":" + section);
    setReading({ id: snapshot.id, index: span.message });
    requestAnimationFrame(() => {
      const row = list.current?.querySelector(`[data-message-index="${span.message}"]`);
      const index = snapshot.sections.slice(0, Number(section))
        .filter((s) => s.message === span.message && s.sectionId === span.sectionId).length;
      const node = [...row?.querySelectorAll<HTMLElement>("[data-section]") ?? []]
        .filter((el) => el.dataset.section === span.sectionId)[index];
      node?.focus({ preventScroll: true });
      const container = list.current;
      if (container && row) container.scrollTop += (node ?? row).getBoundingClientRect().top - container.getBoundingClientRect().top - 76;
    });
  };
  const located = snapshot.sections.find((_, i) => target === snapshot.id + ":" + i);
  const filters = <div className="ps-controls-line">
    <div role="group" aria-label="筛选消息角色" className="ps-role-filters">
      {["", ...roles].map((key) => <button key={key} type="button" aria-pressed={role === key}
        onClick={() => { setFilter(key); selectMessage(0); setCursor(0); }}>{key || "全部"}</button>)}
    </div>
    {previous && <Checkbox checked={onlyNew} onChange={(event) => { setOnlyNew(event.target.checked); selectMessage(0); setCursor(0); }}>仅变化 {added.size}</Checkbox>}
    {snapshot.sections.length > 0 && <Checkbox checked={sections} onChange={(event) => { setSections(event.target.checked); setTarget(""); }}>分段</Checkbox>}
    <Checkbox checked={wrap} onChange={(event) => setWrap(event.target.checked)}>换行</Checkbox>
  </div>;
  const paging = phone && !needle && rows.length > 1;
  return <div className="ps-messages">
    <div className="ps-controls">
      <div className="ps-search-line" data-searching={!!needle}>
        <Input allowClear value={query} prefix={<SearchOutlined />} aria-label="搜索完整提示词" placeholder={phone ? "查找" : "查找内容"}
          onChange={(event) => { setQuery(event.target.value); setCursor(0); setTarget(""); if (list.current) list.current.scrollTop = 0; }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Enter") { event.preventDefault(); locate(active + (event.shiftKey ? -1 : 1)); }
            if (event.key === "Escape" && query) { event.stopPropagation(); setQuery(""); }
          }} />
        {needle && <div className="ps-find-nav">
          <span aria-live="polite">{active} / {count}</span>
          <Button type="text" icon={<UpOutlined />} disabled={!count} aria-label="上一个匹配" onClick={() => locate(active - 1)} />
          <Button type="text" icon={<DownOutlined />} disabled={!count} aria-label="下一个匹配" onClick={() => locate(active + 1)} />
        </div>}
        <Button icon={<FilterOutlined />} type={options || role || changed ? "primary" : "text"}
          aria-label="显示与筛选" aria-expanded={options} onClick={() => setOptions(!options)} />
        {snapshot.sections.length > 0 && <Select className="ps-jump" aria-label="定位分段" showSearch={{ optionFilterProp: ["label", "title"] }}
          value={null} placeholder={phone ? "分段" : located?.title || `定位分段 ${snapshot.sections.length}`}
          onChange={jump} options={snapshot.sections.map((span, index) => ({
            value: String(index), label: `#${span.message + 1} · ${span.title || span.sectionId}`, title: span.sectionId,
          }))} />}
      </div>
      {located && <div className="ps-located">
        <span>{located.title || located.sectionId}</span>
        {located.editable !== false && onOpen && <Button type="link" icon={<EditOutlined />} onClick={() => onOpen(located.sectionId)}>编辑此段</Button>}
      </div>}
      {phone ? <AgentSheet title="显示与筛选" open={options} onClose={() => setOptions(false)}
        extra={<Button type="primary" onClick={() => setOptions(false)}>完成</Button>}>{filters}</AgentSheet>
        : options && filters}
      {!options && (role || changed) && <button type="button" className="ps-active-filter"
        onClick={() => { setFilter(""); setOnlyNew(false); setCursor(0); selectMessage(0); }}>{[role, changed && "仅变化"].filter(Boolean).join(" · ")} ×</button>}
    </div>
    {!rows.length && <div className="ps-no-result" role="status">
      {changed && !added.size ? "与上次请求的消息相同" : "没有匹配的消息"}
      <Button type="link" onClick={clear}>清除筛选</Button>
    </div>}
    <ol ref={list} key={snapshot.id} className="ps-transcript">
      {(phone ? rows.slice(current, current + 1) : rows).map(({ index, message, text, calls, hits, callHits }) => {
        const key = snapshot.id + ":" + index;
        const stat = snapshot.messageStats[index];
        const media = messageMedia(message);
        return <li key={key} data-message-index={index} data-role={messageRole(message)}>
          <div className="ps-message-label">
            {paging ? <div className="ps-message-nav">
              <Button type="text" icon={<LeftOutlined />} aria-label="上一条消息" disabled={!current} onClick={() => selectMessage(rows[current - 1].index)} />
              <select aria-label="选择消息" value={index} onChange={(event) => selectMessage(Number(event.target.value))}>
                {rows.map((row, i) => <option key={row.index} value={row.index}>
                  {changed || role ? `#${row.index + 1}` : `${i + 1}/${rows.length}`} · {ROLES[messageRole(row.message)] ?? messageRole(row.message)}{added.has(row.index) ? " +" : ""}
                </option>)}
              </select>
              <Button type="text" icon={<RightOutlined />} aria-label="下一条消息" disabled={current === rows.length - 1} onClick={() => selectMessage(rows[current + 1].index)} />
            </div> : <><strong>{messageRole(message)}</strong><span>#{index + 1}</span></>}
            {message.type === "function_call" && <code>{String(message.name)}</code>}
            {!phone && stat && <span>{stat.chars.toLocaleString()} 字符 · 约 {stat.tokens.toLocaleString()} tokens</span>}
            {(message.call_id || message.tool_call_id) && <code>{message.call_id || message.tool_call_id}</code>}
            {!paging && added.has(index) && <em>有变化</em>}
            <CopyButton text={[text, calls].filter(Boolean).join("\n")} label="复制这条消息" />
          </div>
          {text && <pre className={wrap ? "" : "is-nowrap"}>
            <MessageBody text={text} spans={sections ? spanMap.get(index) : undefined} hits={hits}
              active={active} onOpen={onOpen} selected={located} onPick={phone ? (span) =>
                setTarget(snapshot.id + ":" + snapshot.sections.indexOf(span)) : undefined} />
          </pre>}
          {media.map((item, i) => <p className="ps-media" key={i}>{item}</p>)}
          {calls && <pre className={wrap ? "ps-calls" : "ps-calls is-nowrap"}>{highlight(calls, callHits, active)}</pre>}
        </li>;
      })}
    </ol>
  </div>;
}
