import { Card, Select, Space, Spin } from "antd";
import { useState } from "react";
import { AgentAuditTable } from "../agent-audit-table";
import { api } from "../api";
import { QueryErrorAlert, TablePagination, useApiQuery } from "../shared";
import type { AgentAudit } from "../types";

const PLATFORM_OPTIONS = [
  { value: "", label: "不限平台" },
  { value: "qq", label: "QQ" },
  { value: "telegram", label: "Telegram" },
];

const RESULT_OPTIONS = [
  { value: "", label: "全部结果" },
  { value: "success", label: "成功" },
  { value: "skipped", label: "跳过" },
  { value: "failed", label: "失败" },
  { value: "unknown", label: "待确认" },
];

export function AgentAuditsPanel({ groupId }: { groupId?: string }): React.JSX.Element {
  const [page, setPage] = useState(1);
  const [result, setResult] = useState("");
  const [platform, setPlatform] = useState("");
  const params = new URLSearchParams();
  if (groupId !== undefined) params.set("groupId", groupId);
  params.set("page", String(page));
  params.set("pageSize", "20");
  params.set("result", result);
  if (groupId === undefined && platform) params.set("platform", platform);
  const query = useApiQuery({
    queryKey: ["agent-audits", params.toString()],
    keepPreviousData: false,
    fetcher: (signal) => api<AgentAudit[]>(
      `/agent/audits?${params}`,
      { signal },
    ).then((r) => ({ rows: r.data, total: r.meta.total ?? 0 })),
  });
  return <Card extra={<Space wrap>
    {groupId === undefined && (
      <Select
        aria-label="按群平台筛选"
        value={platform}
        onChange={(value) => { setPlatform(value); setPage(1); }}
        options={PLATFORM_OPTIONS}
        style={{ width: 128 }}
      />
    )}
    <Select
      aria-label="按结果筛选"
      value={result}
      onChange={(value) => { setResult(value); setPage(1); }}
      options={RESULT_OPTIONS}
      style={{ width: 120 }}
    />
  </Space>}>{
    query.error && !query.data
      ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : <Spin spinning={query.loading}>
        <AgentAuditTable data={query.data?.rows ?? []} showPlatform />
        <TablePagination current={page} total={query.data?.total ?? 0} onChange={setPage} />
      </Spin>
  }</Card>;
}
