import { platformName, platformScope, useWorkspace } from "../workspace";
import { HistoryOutlined, MessageOutlined, ReloadOutlined, SafetyCertificateOutlined, UnorderedListOutlined } from "@ant-design/icons";
import { Alert, Button, Segmented, Skeleton, Tabs, Tag, Tooltip } from "antd";
import { useSearchParams } from "react-router-dom";
import { QueryErrorAlert, useApiQuery } from "../shared";
import { updateSearchParams } from "../sandbox/sandbox-meta";
import { scheduleApi } from "./schedule-api";
import { formatLocal, parseScheduleTab, relativeTo, resultTone } from "./schedule-meta";
import type { ScheduleTab } from "./schedule-meta";
import { PolicyTab } from "./PolicyTab";
import { PrivateTab } from "./PrivateTab";
import { RunsTab } from "./RunsTab";
import { TasksTab } from "./TasksTab";
import type { ScheduleSettings, ScheduleStatusData } from "./types";

const STATUS_POLL_MS = 30_000;

function ScheduleStatusBar({ status, refreshing, onRefresh, onOpen }: { status: ScheduleStatusData; refreshing: boolean; onRefresh: () => void; onOpen: (id: number) => void }): React.JSX.Element {
  const tone = !status.ready ? "error" : status.enabled ? "ok" : "warn";
  const next = status.upcoming[0];
  const failedToday = Object.entries(status.today.results).filter(([key]) => resultTone(key) === "error").reduce((sum, [, value]) => sum + value, 0);
  const label = !status.ready ? "数据表未迁移" : status.enabled ? "运行中" : "已关闭";
  const detail = !status.ready
    ? "执行 nb orm upgrade 后刷新"
    : next
      ? `下一个：${formatLocal(next.nextRunAt)}（${relativeTo(next.nextRunAt, status.now)}）· ${next.groupName ?? next.groupId} ·「${next.title}」`
      : "当前没有待执行的任务";
  return (
    <section className={`sbx-status is-${tone}`} aria-label="定时任务状态">
      <div className="sbx-status-main">
        <span className={`sbx-dot is-${tone}`} aria-hidden="true" />
        <div className="sbx-status-copy">
          <strong>定时任务 · {label}</strong>
          {next && status.ready
            ? <button className="sch-link sch-upcoming" type="button" title={detail} onClick={() => onOpen(next.id)}>{detail}</button>
            : <span>{detail}</span>}
        </div>
      </div>
      <div className="sbx-status-chips">
        <Tag color={status.counts.active ? "green" : undefined}>运行中 {status.counts.active ?? 0}</Tag>
        <Tag color={status.counts.paused ? "gold" : undefined}>已暂停 {status.counts.paused ?? 0}</Tag>
        <Tooltip title="有进行中任务的群">
          <Tag>{status.groups} 个群</Tag>
        </Tooltip>
        <Tooltip title={`按北京时间统计 ${status.today.day ?? "今天"}，跳过或推迟的任务不计入`}>
          <Tag color={status.today.runs ? "processing" : undefined}>全平台今日执行 {status.today.runs}</Tag>
        </Tooltip>
        {failedToday > 0 && <Tag color="red">全平台今日失败 {failedToday}</Tag>}
        {status.private && (
          <Tooltip title={`${status.private.users} 人的私聊提醒，其中 ${status.private.fromGroups} 条是在群里设的`}>
            <Tag color={status.private.active ? "blue" : undefined}>私聊提醒 {status.private.active + status.private.paused}</Tag>
          </Tooltip>
        )}
      </div>
      <div className="sbx-status-actions">
        <Button size="small" icon={<ReloadOutlined />} loading={refreshing} onClick={onRefresh}>刷新</Button>
      </div>
    </section>
  );
}

export function SchedulesPage(): React.JSX.Element {
  const [searchParams, setSearchParams] = useSearchParams();
  const { platforms } = useWorkspace();
  const platform = platformScope(platforms, searchParams.get("platform"));
  const qq = platform !== "telegram";
  const requested = parseScheduleTab(searchParams.get("schedules.tab"));
  const tab = requested === "private" && !qq ? "tasks" : requested;
  const statusQuery = useApiQuery<ScheduleStatusData>({
    queryKey: ["schedule-status", platform],
    fetcher: (signal) => scheduleApi.status(platform, signal),
    pollMs: STATUS_POLL_MS,
    keepPreviousData: false,
    invalidation: { resources: ["schedules"] },
  });
  // 策略决定新建表单能不能选“唤醒 Agent”；页面级取一次，保存策略后经 hub 刷新。
  const settingsQuery = useApiQuery<{ settings: ScheduleSettings; defaults: ScheduleSettings }>({
    queryKey: ["schedule-settings"],
    fetcher: (signal) => scheduleApi.settings(signal),
    invalidation: { resources: ["schedules"] },
  });
  const { reload } = statusQuery;

  const selectPlatform = (value: string) => {
    setSearchParams(updateSearchParams(searchParams, {
      platform: value,
      "schedules.group": null,
      "schedules.runGroup": null,
      "schedules.page": null,
      "schedules.task": null,
      "schedules.channel": null,
      "schedules.tab": requested === "tasks" || (requested === "private" && value === "telegram") ? null : requested,
    }), { replace: true });
  };

  const setTab = (next: ScheduleTab, extra: Record<string, string | null> = {}) => {
    setSearchParams(updateSearchParams(searchParams, { "schedules.tab": next === "tasks" ? null : next, ...extra }), { replace: true });
  };

  const openTask = (id: number) => setTab("tasks", { "schedules.task": String(id) });
  const status = statusQuery.data;
  if (!status) {
    return (
      <div className="sbx-page sch-page">
        <h2 className="sbx-title">定时任务</h2>
        {statusQuery.error ? <QueryErrorAlert error={statusQuery.error} onRetry={reload} /> : <Skeleton active />}
      </div>
    );
  }

  return (
    <div className="sbx-page sch-page">
      <div className="sbx-heading">
        <div className="sch-heading">
          <h2 className="sbx-title">定时任务</h2>
          {platforms && platforms.length > 1 && tab !== "policy" && (
            <Segmented aria-label="任务平台" value={platform} onChange={(value) => selectPlatform(String(value))}
              options={[{ label: "全部", value: "" }, ...platforms.map((key) => ({ value: key, label: platformName(key) }))]} />
          )}
        </div>
        <p>{tab === "policy" ? "策略与限额对所有已接入平台生效。" : qq ? "跟踪群任务和私聊提醒，按执行记录追溯每一次唤醒。" : "查看 Telegram 群内确认的任务与执行记录。新建和修改请在对应群内确认。"}</p>
      </div>
      <ScheduleStatusBar status={status} refreshing={statusQuery.refreshing} onRefresh={reload} onOpen={openTask} />
      {!status.ready && (
        <Alert
          className="section-alert"
          type="warning"
          showIcon
          message="定时任务的数据表还没有创建"
          description="在 Bot 目录执行 nb orm upgrade 迁移数据库后刷新本页；在那之前 Agent 的定时任务工具会提示“暂不可用”。"
        />
      )}
      <Tabs
        activeKey={tab}
        onChange={(key) => setTab(key as ScheduleTab)}
        destroyOnHidden
        items={[
          {
            key: "tasks",
            label: <span><UnorderedListOutlined /> 任务</span>,
            children: <TasksTab
                key={platform} platform={platform}
                status={status}
                agentModeAllowed={settingsQuery.data?.settings.allowAgentMode ?? true}
                mentionAllWho={settingsQuery.data?.settings.mentionAllWho}
                maxMentionMembers={settingsQuery.data?.settings.maxMentionMembers}
              />,
          },
          ...(qq ? [{
            key: "private",
            label: <span><MessageOutlined /> 私聊提醒</span>,
            children: <PrivateTab now={status.now} />,
          }] : []),
          {
            key: "runs",
            label: <span><HistoryOutlined /> 运行记录</span>,
            children: <RunsTab key={platform} platform={platform} onOpenTask={openTask} />,
          },
          { key: "policy", label: <span><SafetyCertificateOutlined /> 策略与限额</span>, children: <PolicyTab /> },
        ]}
      />
    </div>
  );
}
