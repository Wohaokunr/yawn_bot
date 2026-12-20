import {
  AppstoreOutlined,
  CodeOutlined,
  DashboardOutlined,
  FolderOpenOutlined,
  HistoryOutlined,
  InboxOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
} from "@ant-design/icons";
import { Button, Skeleton, Tabs } from "antd";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { QueryErrorAlert, useApiQuery } from "../shared";
import { ConsoleTab } from "./ConsoleTab";
import { FilesTab } from "./FilesTab";
import { InboxTab } from "./InboxTab";
import { KitLibrary } from "./KitLibrary";
import { OverviewTab } from "./OverviewTab";
import { PolicyTab } from "./PolicyTab";
import { RunsTab } from "./RunsTab";
import { sandboxApi } from "./sandbox-api";
import { describeAccess, parseSandboxTab, sandboxNetwork, SANDBOX_STATE_META, updateSearchParams } from "./sandbox-meta";
import type { SandboxTab } from "./sandbox-meta";
import type { SandboxStatus } from "./types";

const STATUS_POLL_MS = 15_000;

function ComputerHeader({ status, checking, recheck, openConsole }: {
  status: SandboxStatus;
  checking: boolean;
  recheck: () => void;
  openConsole: () => void;
}) {
  const meta = SANDBOX_STATE_META[status.state];
  const health = status.health;
  const checks = health?.isolation.checks;
  const detail = status.state === "disabled"
    ? "启动 sandbox 服务并配置执行地址后，即可查看运行记录、浏览文件和使用控制台。"
    : status.error?.message ?? (status.state === "ready" ? describeAccess(status.settings) : meta.hint);
  return <section className="vm-cover" aria-label="虚拟电脑状态">
    <div className="vm-serial">YAWN  /  TERMINAL <i className={"sbx-dot is-" + meta.tone} /></div>
    <h2 aria-live="polite">虚拟电脑 <b>· {meta.label}</b></h2>
    <p>{detail}</p>
    {health && <div className="vm-vitals">
      <span>Python {health.python}</span>
      <span title="运行中 / 排队中 / 并发上限">{health.running} 执行 · {health.waiting} 排队 · {health.concurrency} 并发</span>
      <span>{sandboxNetwork(health).label}</span>
      <span>{checks?.privilegeDrop ? "独立用户" : "未降权"}</span>
    </div>}
    <div className="vm-actions">
      {status.consoleAvailable
        ? <Button type="primary" icon={<CodeOutlined />} onClick={openConsole}>打开控制台</Button>
        : <Link className="vm-config" to="/environment?env.q=AGENT_SANDBOX">配置连接 ↗</Link>}
      <Button ghost icon={<ReloadOutlined />} loading={checking} onClick={recheck}>重新检测</Button>
    </div>
  </section>;
}

export function SandboxPage(): React.JSX.Element {
  const [searchParams, setSearchParams] = useSearchParams();
  const requested = parseSandboxTab(searchParams.get("sandbox.tab"));
  // “重新检测”只让下一次请求绕过后端 15 秒健康缓存，轮询仍走缓存。
  const bypassCache = useRef(false);
  const [drafts] = useState(() => new Map<string, string>());
  const statusQuery = useApiQuery<SandboxStatus>({
    queryKey: ["sandbox-status"],
    fetcher: (signal) => {
      const refresh = bypassCache.current;
      bypassCache.current = false;
      return sandboxApi.status(refresh, signal);
    },
    invalidation: { resources: ["sandbox"] },
  });
  const { reload } = statusQuery;

  // 状态条轻量轮询：只在标签页可见时刷新，后台标签页不打扰沙箱。
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible" && statusQuery.data?.configured) reload();
    }, STATUS_POLL_MS);
    return () => window.clearInterval(timer);
  }, [reload, statusQuery.data?.configured]);

  const setTab = (next: SandboxTab, extra: Record<string, string | null> = {}) => {
    setSearchParams(
      updateSearchParams(searchParams, { "sandbox.tab": next === "overview" ? null : next, ...extra }),
      { replace: true },
    );
  };

  const status = statusQuery.data;
  if (!status) {
    return (
      <div className="sbx-page">
        <h2 className="sbx-title">虚拟电脑</h2>
        {statusQuery.error ? <QueryErrorAlert error={statusQuery.error} onRetry={reload} /> : <Skeleton active />}
      </div>
    );
  }

  const offline = !status.online;
  const tab = offline && !["kits", "inbox", "policy"].includes(requested) ? "kits" : requested;
  return (
    <div className="sbx-page">
      <ComputerHeader status={status} checking={statusQuery.refreshing}
        recheck={() => { bypassCache.current = true; reload(); }}
        openConsole={() => setTab("console")} />
      <Tabs
        className="sbx-tabs"
        activeKey={tab}
        onChange={(key) => setTab(key as SandboxTab)}
        destroyOnHidden
        items={[
          ...(!offline ? [{ key: "overview", label: <span><DashboardOutlined /> 概览</span>, children: <OverviewTab status={status} onOpenRuns={(extra) => setTab("runs", extra)} onOpenInbox={(extra) => setTab("inbox", extra)} /> }] : []),
          { key: "kits", label: <span><AppstoreOutlined /> 能力目录</span>, children: <KitLibrary /> },
          {
            key: "inbox",
            label: <span><InboxOutlined /> 附件收件箱{status.inbox?.today.imported ? <small> · 今日入箱 {status.inbox.today.imported} 个</small> : null}</span>,
            children: <InboxTab status={status} onOpenFile={(ws, dir, path) => setTab("files", { "sandbox.ws": ws, "sandbox.dir": dir || null, "sandbox.file": path })} />,
          },
          ...(!offline ? [
          { key: "runs", label: <span><HistoryOutlined /> 运行历史</span>, children: <RunsTab /> },
          { key: "files", label: <span><FolderOpenOutlined /> 工作区文件</span>, children: <FilesTab status={status} /> },
          { key: "console", label: <span><CodeOutlined /> 控制台</span>, children: <ConsoleTab status={status} drafts={drafts} /> },
          ] : []),
          { key: "policy", label: <span><SafetyCertificateOutlined /> 策略与限额</span>, children: <PolicyTab status={status} /> },
        ]}
      />
    </div>
  );
}
