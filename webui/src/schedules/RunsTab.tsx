import { platformName, scopeLink } from "../workspace";
import { Empty, Input, Select, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { QueryErrorAlert, useApiQuery } from "../shared";
import { updateSearchParams } from "../sandbox/sandbox-meta";
import { scheduleApi } from "./schedule-api";
import { formatDurationMs, formatLocal, MODE_META, RESULT_FILTERS, resultColor } from "./schedule-meta";
import { traceLink } from "./TasksTab";
import type { ScheduleRunItem } from "./types";

export function RunsTab({ platform, onOpenTask }: { platform: string; onOpenTask: (taskId: number) => void }): React.JSX.Element {
  const [searchParams, setSearchParams] = useSearchParams();
  const group = searchParams.get("schedules.runGroup") ?? "";
  const result = searchParams.get("schedules.result") ?? "";
  const qq = platform !== "telegram";
  const channel = qq ? searchParams.get("schedules.channel") ?? "" : "group";
  const [draftGroup, setDraftGroup] = useState(group);
  useEffect(() => setDraftGroup(group), [group]);
  const patch = (values: Record<string, string | null>) => setSearchParams(updateSearchParams(searchParams, values), { replace: true });

  const runsQuery = useApiQuery<{ ready: boolean; items: ScheduleRunItem[] }>({
    queryKey: ["schedule-runs", platform, group, result, channel],
    fetcher: (signal) => scheduleApi.runs({ platform, group, result, channel, limit: 200 }, signal),
    invalidation: { resources: ["schedules"] },
  });

  const columns: ColumnsType<ScheduleRunItem> = [
    {
      title: "时间",
      dataIndex: "at", className: "sch-col-at",
      width: 170,
      render: (value: string, row) => (
        <div className="sch-task-cell">
          <span>{formatLocal(value)}</span>
          {row.planned && row.planned !== value && <span className="sbx-muted">计划 {formatLocal(row.planned)}</span>}
        </div>
      ),
    },
    {
      title: "任务",
      key: "task", className: "sch-col-task",
      render: (_, row) => row.channel === "private" ? (
        <div className="sch-task-cell">
          <span><Tag color="blue">私聊</Tag>{row.ref} {row.title}</span>
          <span className="sbx-muted">QQ {row.userId} · {row.mode === "agent" ? "到点替他去办" : "到点提醒"}</span>
        </div>
      ) : (
        <div className="sch-task-cell">
          <button type="button" className="sch-link" onClick={() => row.taskId != null && onOpenTask(row.taskId)}>#{row.taskId} {row.title}</button>
          <span className="sbx-muted">{row.platform && platformName(row.platform) + " · "}{row.groupName ?? row.groupId} · {MODE_META[row.mode]?.label ?? row.mode}</span>
        </div>
      ),
    },
    {
      title: "结果",
      key: "result", className: "sch-col-result",
      width: 170,
      render: (_, row) => <Tag color={resultColor(row.result)}>{row.label ?? row.result}</Tag>,
    },
    {
      title: "说明",
      key: "detail", className: "sch-col-detail",
      render: (_, row) => (
        <div className="sch-task-cell">
          {row.preview && <span className="sch-history-preview">{row.preview}</span>}
          {row.error && <span className="sch-bad">{row.error}</span>}
          <span className="sbx-muted">
            {row.ms != null ? formatDurationMs(row.ms) : ""}
            {row.late ? ` · 迟到 ${row.late} 分钟` : ""}
            {row.trace && row.groupId && <> · <Link to={scopeLink(traceLink(row.groupId, row.trace), row.platform ?? platform)}>执行轨迹</Link></>}
          </span>
        </div>
      ),
    },
  ];

  return (
    <div>
      <div className="sbx-toolbar">
        <Input
          allowClear
          value={draftGroup}
          onChange={(event) => setDraftGroup(event.target.value)}
          onPressEnter={() => patch({ "schedules.runGroup": draftGroup.trim() || null })}
          onBlur={() => draftGroup.trim() !== group && patch({ "schedules.runGroup": draftGroup.trim() || null })}
          placeholder="群组 ID"
          style={{ width: 130 }}
          aria-label="按群筛选运行记录"
        />
        <Select value={result} onChange={(value) => patch({ "schedules.result": value || null })} options={RESULT_FILTERS} style={{ width: 170 }} aria-label="按结果筛选" />
        {qq && <Select value={channel} onChange={(value) => patch({ "schedules.channel": value || null })} style={{ width: 130 }} aria-label="按渠道筛选"
          options={[{ value: "", label: "群 + 私聊" }, { value: "group", label: "只看群任务" }, { value: "private", label: "只看私聊提醒" }]} />}
        <span className="sbx-muted">每个任务保留最近若干条记录（策略里可调）</span>
      </div>
      {runsQuery.error && <QueryErrorAlert error={runsQuery.error} onRetry={runsQuery.reload} />}
      <Table className="sch-records sch-runs-table"
        size="small"
        rowKey={(row) => `${row.channel ?? "group"}-${row.userId ?? ""}-${row.taskId ?? row.ref ?? ""}-${row.at}-${row.result}`}
        loading={runsQuery.loading}
        columns={columns}
        dataSource={runsQuery.data?.items ?? []}
        pagination={{ pageSize: 30, hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有运行记录" /> }}
        scroll={{ x: 760 }}
      />
    </div>
  );
}
