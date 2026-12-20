import { ArrowLeftOutlined, ArrowRightOutlined, SearchOutlined } from "@ant-design/icons";
import { Button, Empty, Input, Pagination, Skeleton } from "antd";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { memberDisplayName } from "../agent-meta";
import { api } from "../api";
import { useDebouncedValue } from "../directory/components";
import { isEntityId } from "../entity-id";
import { formatTime, QueryErrorAlert, useApiQuery } from "../shared";
import type { MemorySubjectItem } from "../types";
import { useAgentPage } from "../agent-workspace/PagedRows";
import { MemoriesPanel } from "./MemoriesPanel";

export function MemberProfilesPanel({ groupId, readOnly = false }: { groupId: string; readOnly?: boolean }): React.JSX.Element {
  const [params, setParams] = useSearchParams();
  const requested = params.get("profiles.userId") ?? "";
  const subject = isEntityId(requested) ? requested : "";
  const { phone, page, pageSize, setPage } = useAgentPage();
  const [search, setSearch] = useState("");
  const term = useDebouncedValue(search.trim());
  const filter = subject ? "subjectUserId=" + subject : `page=${page}&search=${encodeURIComponent(term)}&pageSize=${pageSize}`;
  const query = useApiQuery({
    queryKey: ["agent-memory-subjects", groupId, filter, readOnly],
    keepPreviousData: false,
    fetcher: (signal) => api<MemorySubjectItem[]>(`/agent/groups/${groupId}/memories/subjects?${filter}`, { signal })
      .then(({ data, meta }) => ({ rows: data, total: meta.total ?? 0 })),
    invalidation: {
      resources: ["agent_memory", "agent_member_data", "agent_group_data"],
      scope: { groupId },
    },
  });

  const show = (value?: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set("profiles.userId", value);
    else next.delete("profiles.userId");
    setParams(next, { replace: !value });
  };
  const rows = query.data?.rows ?? [];
  const selected = rows.find((row) => row.userId === subject);
  return <section className="memory-archive">
    {subject ? <header>
      <Button icon={<ArrowLeftOutlined />} onClick={() => show()}>成员列表</Button>
      <h3>{memberDisplayName(selected?.groupNickname, selected?.nickname, subject)}</h3>
      {selected && <span>{subject}</span>}
      {!readOnly && <Button onClick={() => {
        const next = new URLSearchParams(params);
        next.set("tab", "relations");
        next.set("relations.view", "graph");
        next.set("relations.member", subject);
        setParams(next);
      }}>查看群内关系</Button>}
    </header> : <>
      <header>
        <h3>成员画像 <span>{query.data?.total ?? "—"}</span></h3>
        <Input prefix={<SearchOutlined />} allowClear aria-label="搜索成员" placeholder="昵称或成员编号"
          maxLength={120} value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
      </header>
      <small>{readOnly ? "仅展示已开放的成员画像。" : "根据群记忆自动汇总。已退出记忆的成员不会出现。"}</small>
    </>}
    {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : subject ? <MemoriesPanel key={subject} groupId={groupId} subject={subject} readOnly={readOnly} />
      : !query.data ? <Skeleton active />
      : rows.length ? <div className="memory-grid">
        {rows.map((row) => <button key={row.userId} type="button" onClick={() => show(row.userId)}>
          <strong>{memberDisplayName(row.groupNickname, row.nickname, row.userId)} <ArrowRightOutlined /></strong>
          <span>{row.userId} · {formatTime(row.updatedAt).slice(0, 10)}</span>
          <footer>画像 {row.counts.profile}　核心 {row.counts.core}　置顶 {row.counts.manual}</footer>
        </button>)}
      </div> : <Empty description={term ? "未找到符合条件的成员" : "暂无成员画像"} />}
    {!subject && <Pagination current={page} total={query.data?.total} pageSize={pageSize} simple={phone} hideOnSinglePage showSizeChanger={false} onChange={setPage} />}
  </section>;
}
