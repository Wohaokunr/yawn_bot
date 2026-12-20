import { FilterOutlined, SearchOutlined } from "@ant-design/icons";
import { Button, Input, Pagination, Select } from "antd";
import { useRef, useState } from "react";
import { AdminEmpty } from "../shared";
import { AgentSheet } from "../agent-workspace/AgentSheet";
import type { PromptCatalog } from "./prompt-meta";
import { PromptSection, type Section } from "./PromptSection";

const PER_PAGE = 6;

export function sectionPage(rows: Section[], selected: string, page: number): number {
  const index = rows.findIndex((row) => row.id === selected);
  return index >= 0 ? Math.floor(index / PER_PAGE) + 1
    : Math.min(Math.max(1, Math.floor(page) || 1), Math.ceil(rows.length / PER_PAGE) || 1);
}

export function PromptCatalogList({
  rows, groups, counts, filters, group, filter, query, selected, page, onChange, onEdit,
}: {
  rows: Section[];
  groups: PromptCatalog["categories"];
  counts: Record<string, { total: number; modified: number }>;
  filters: Array<{ value: string; label: string }>;
  group: string;
  filter: string;
  query: string;
  selected: string;
  page: number;
  onChange: (key: "group" | "filter" | "q" | "page", value: string) => void;
  onEdit: (id: string) => void;
}): React.JSX.Element {
  const list = useRef<HTMLElement>(null);
  const [showFilters, setShowFilters] = useState(false);
  const options = [{ key: "all", label: "全部分类", hint: "" }, ...groups];
  const filtered = filter !== "all" || group !== "all";
  const hint = groups.find((item) => item.key === group)?.hint;
  const stateFilter = <Select aria-label="分段筛选" value={filter} onChange={(value) => onChange("filter", value)}
    options={filters.map((item) => item.value === "all" ? { ...item, label: "全部状态" } : item)} />;
  const total = Object.values(counts).reduce((sum, entry) => sum + entry.total, 0);
  return <div className="pst-body">
    <nav className="pst-cats" aria-label="提示词分类">
      {options.map((item) => {
        const count = counts[item.key];
        return <button key={item.key} type="button" onClick={() => onChange("group", item.key)}
          aria-pressed={group === item.key} title={item.hint}>
          <span>{item.label}</span>
          <span className="pst-cat-count">
            {!!count?.modified && <em title={`修改了 ${count.modified} 处`} />}
            {item.key === "all" ? total : count?.total ?? 0}
          </span>
        </button>;
      })}
    </nav>
    <section ref={list} className="pst-main">
      <div className="pst-filters">
        <Input allowClear value={query} prefix={<SearchOutlined />} onChange={(event) => onChange("q", event.target.value)}
          placeholder="搜索标题或正文" aria-label="搜索提示词分段" className="pst-search" />
        <Button icon={<FilterOutlined />} aria-label="目录筛选" aria-haspopup="dialog"
          className="pst-show-filter" type={filtered ? "primary" : "default"} onClick={() => setShowFilters(true)} />
        <AgentSheet title="筛选提示词" open={showFilters} onClose={() => setShowFilters(false)}>
          <div className="pst-filter-sheet">
            <label>分类<Select aria-label="分类" value={group} onChange={(value) => onChange("group", value)}
              options={options.map(({ key, label }) => ({ value: key, label }))} /></label>
            <label>状态{stateFilter}</label>
            <Button type="primary" onClick={() => setShowFilters(false)}>显示 {rows.length} 个分段</Button>
          </div>
        </AgentSheet>
        {stateFilter}
        {filtered && <button type="button" className="pst-applied" onClick={() => setShowFilters(true)}>
          {[group !== "all" && groups.find((item) => item.key === group)?.label,
            filter !== "all" && filters.find((item) => item.value === filter)?.label].filter(Boolean).join(" · ")} · {rows.length} 段
        </button>}
        {rows.length > PER_PAGE && <Pagination simple={{ readOnly: true }} current={page} total={rows.length} pageSize={PER_PAGE}
          showSizeChanger={false} onChange={(value) => {
            onChange("page", String(value));
            list.current?.scrollIntoView?.({ block: "start" });
          }} />}
      </div>
      {hint && <p className="pst-hint">{hint}</p>}
      {!rows.length ? <AdminEmpty description="没有匹配的分段" /> : rows.slice((page - 1) * PER_PAGE, page * PER_PAGE).map((row) =>
        <PromptSection key={row.id} query={query} row={row} active={row.id === selected}
          onOpen={() => onEdit(row.id)} />)}
    </section>
  </div>;
}
