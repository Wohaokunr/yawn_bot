import { Card, Select, Space, Spin } from "antd";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { platformScope, useWorkspace } from "../workspace";
import { PLATFORM_OPTIONS } from "../directory/directory-meta";
import { AuditTable } from "../agent-audit-table";
import { useAgentPage } from "../agent-workspace/PagedRows";
import { api } from "../api";
import { QueryErrorAlert, TablePagination, useApiQuery } from "../shared";
import type { AgentAudit, WebAudit } from "../types";

const RESULT_OPTIONS = [
  { value: "", label: "全部结果" },
  { value: "success", label: "成功" },
  { value: "skipped", label: "跳过" },
  { value: "failed", label: "失败" },
  { value: "unknown", label: "待确认" },
];

export function AgentAuditsPanel({ groupId, web = false }: { groupId?: string; web?: boolean }): React.JSX.Element {
  const { page, pageSize, setPage } = useAgentPage();
  const [result, setResult] = useState("");
  const { platforms } = useWorkspace();
  const [search, setSearch] = useSearchParams();
  const platform = platformScope(platforms, search.get("platform"));
  const globalAgent = !web && groupId === undefined;
  const path = web ? "/web-audits" : "/agent/audits";
  const params = new URLSearchParams();
  if (groupId !== undefined) params.set("groupId", groupId);
  params.set("page", String(page));
  params.set("pageSize", String(pageSize));
  params.set("result", result);
  if (globalAgent && platform) params.set("platform", platform);
  const query = useApiQuery({
    queryKey: [path, params.toString()],
    keepPreviousData: false,
    fetcher: (signal) => api<Array<AgentAudit | WebAudit>>(
      `${path}?${params}`,
      { signal },
    ).then((r) => ({ rows: r.data, total: r.meta.total ?? 0 })),
  });
  return <Card className="audit-card" title={`${query.data?.total ?? "—"} 条记录`} extra={<Space wrap>
    {globalAgent && platforms?.length !== 1 && (
      <Select
        aria-label="按群平台筛选"
        value={platform}
        onChange={(value) => {
          const next = new URLSearchParams(search);
          if (value) next.set("platform", value); else next.delete("platform");
          setPage(1);
          setSearch(next, { replace: true });
        }}
        options={[...PLATFORM_OPTIONS]}
        style={{ width: 128 }}
      />
    )}
    <Select
      aria-label={web ? "按 WebUI 操作结果筛选" : "按结果筛选"}
      value={result}
      onChange={(value) => { setResult(value); setPage(1); }}
      options={web ? RESULT_OPTIONS.filter(({ value }) => !value || value === "success" || value === "failed") : RESULT_OPTIONS}
      style={{ width: 120 }}
    />
  </Space>}>{
    query.error
      ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : <Spin spinning={query.loading}>
        {query.data && <AuditTable rows={query.data.rows} />}
        <TablePagination current={page} pageSize={pageSize} total={query.data?.total ?? 0} onChange={setPage} />
      </Spin>
  }</Card>;
}
