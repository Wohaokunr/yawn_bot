import {
  AuditOutlined,
  BookOutlined,
  BugOutlined,
  DashboardOutlined,
  FileTextOutlined,
  IdcardOutlined,
  LockOutlined,
  MessageOutlined,
  SettingOutlined,
  ShareAltOutlined,
  SmileOutlined,
} from "@ant-design/icons";
import { Spin } from "antd";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { useOutletContext, useParams, useSearchParams } from "react-router-dom";
import { api } from "./api";
import { platformName } from "./workspace";
import { MobileAgentMenu } from "./agent-workspace/MobileAgentMenu";
import { AgentCockpit } from "./agent-workspace/AgentCockpit";
import { AgentStatusBar } from "./agent-workspace/AgentStatusBar";
import { AgentViews } from "./agent-workspace/AgentSheet";
import { AGENT_NAV, AGENT_NAV_ORDER, AGENT_TAB_KEYS } from "./agent-workspace/nav";
import { useAgentTabShortcuts } from "./agent-workspace/shortcuts";
import { GroupWorkspaceSwitch } from "./group-workspace";
import { PageHeader, QueryErrorAlert, useApiQuery } from "./shared";
import type { AgentDiagnostics } from "./types";

const LazyAgentConfigPanel = lazy(() =>
  import("./agent-panels/AgentConfigPanel").then(({ AgentConfigPanel }) => ({ default: AgentConfigPanel })),
);
const LazyPersonaPanel = lazy(() =>
  import("./agent-panels/PersonaPanel").then(({ PersonaPanel }) => ({ default: PersonaPanel })),
);
const LazyMemoriesPanel = lazy(() =>
  import("./agent-panels/MemoriesPanel").then(({ MemoriesPanel }) => ({ default: MemoriesPanel })),
);
const LazyMemberProfilesPanel = lazy(() =>
  import("./agent-panels/MemberProfilesPanel").then(({ MemberProfilesPanel }) => ({ default: MemberProfilesPanel })),
);
const LazyRelationsPanel = lazy(() =>
  import("./agent-panels/RelationsPanel").then(({ RelationsPanel }) => ({ default: RelationsPanel })),
);
const LazyAgentMessagesPanel = lazy(() =>
  import("./agent-panels/AgentMessagesPanel").then(({ AgentMessagesPanel }) => ({ default: AgentMessagesPanel })),
);
const LazyAgentDebugger = lazy(() =>
  import("./agent-debug/AgentDebugger").then(({ AgentDebugger }) => ({ default: AgentDebugger })),
);
const LazyPromptStudio = lazy(() =>
  import("./agent-prompts/PromptStudio").then(({ PromptStudio }) => ({ default: PromptStudio })),
);
const LazyPrivacyPanel = lazy(() =>
  import("./agent-panels/PrivacyPanel").then(({ PrivacyPanel }) => ({ default: PrivacyPanel })),
);
const LazyAgentAuditsPanel = lazy(() =>
  import("./agent-panels/AgentAuditsPanel").then(({ AgentAuditsPanel }) => ({ default: AgentAuditsPanel })),
);

const NAV_ICONS: Record<string, React.ReactNode> = {
  overview: <DashboardOutlined />,
  config: <SettingOutlined />,
  persona: <SmileOutlined />,
  memories: <BookOutlined />,
  profiles: <IdcardOutlined />,
  relations: <ShareAltOutlined />,
  messages: <MessageOutlined />,
  debug: <BugOutlined />,
  prompts: <FileTextOutlined />,
  privacy: <LockOutlined />,
  audit: <AuditOutlined />,
};

// 诊断数据每 30 秒在页面可见时刷新一次，状态条与驾驶舱共用这一份。
const DIAGNOSTICS_POLL_MS = 30_000;
const AUTO_REFRESH_KEY = "yawnbot.agent.autoRefresh";

function readAutoRefresh(): boolean {
  try {
    return window.localStorage.getItem(AUTO_REFRESH_KEY) !== "off";
  } catch {
    return true;
  }
}

function writeAutoRefresh(value: boolean): void {
  try {
    window.localStorage.setItem(AUTO_REFRESH_KEY, value ? "on" : "off");
  } catch {
    // 隐私模式等场景写不进去就只在本次会话生效。
  }
}

interface AgentGroupDetail {
  platform: string;
  groupId: string;
  groupName?: string | null;
  memberCount: number;
}

function AgentPanelFallback(): React.JSX.Element {
  return <div style={{ display: "grid", minHeight: 180, placeItems: "center" }}><Spin /></div>;
}

function panel(content: React.ReactNode): React.JSX.Element {
  return <Suspense fallback={<AgentPanelFallback />}>{content}</Suspense>;
}

function shortcutDigit(key: string): string {
  const index = AGENT_NAV_ORDER.indexOf(key);
  if (index < 0 || index > 9) return "";
  return index === 9 ? "0" : String(index + 1);
}

function navBadge(key: string, diagnostics: AgentDiagnostics | null): "error" | "warning" | null {
  if (!diagnostics) return null;
  if (key === "overview") {
    if (diagnostics.blockers.some((item) => item.severity === "error")) return "error";
    if (diagnostics.blockers.some((item) => item.severity === "warning")) return "warning";
  }
  if (key === "memories" && (diagnostics.memory.rebuildRequired || diagnostics.memory.consecutiveFailures > 0)) {
    return "warning";
  }
  return null;
}

export function AgentDetailPage(): React.JSX.Element {
  const { groupId = "" } = useParams();
  return <AgentWorkspace key={groupId} groupId={groupId} />;
}

const menuArea = (key: string) => ["overview", "config", "debug", "privacy", "audit"].includes(key) ? "admin" : "chat";

function AgentWorkspace({ groupId }: { groupId: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedTab = searchParams.get("tab") ?? "overview";
  const tab = AGENT_TAB_KEYS.has(requestedTab) ? requestedTab : "overview";
  // 访问过的面板保持挂载，切走再回来时草稿、调试基准等本地状态都还在。
  const mobile = useOutletContext<HTMLElement | null>();
  const nav = useRef<HTMLDivElement>(null);
  const [area, setArea] = useState(menuArea(tab));
  const [visited, setVisited] = useState<Set<string>>(() => new Set([tab]));
  const groupQuery = useApiQuery({
    queryKey: ["agent-group-detail", groupId],
    fetcher: (signal) => api<AgentGroupDetail>(`/groups/${groupId}`, { signal }).then((response) => response.data),
    invalidation: {
      resources: ["agent_group_data", "agent_config"],
      scope: { groupId },
    },
  });
  const [autoRefresh, setAutoRefresh] = useState(readAutoRefresh);
  const diagnosticsQuery = useApiQuery({
    pollMs: autoRefresh ? DIAGNOSTICS_POLL_MS : null,
    queryKey: ["agent-diagnostics", groupId],
    fetcher: (signal) => api<AgentDiagnostics>(
      `/agent/groups/${groupId}/diagnostics`,
      { signal },
    ).then((response) => response.data),
    invalidation: {
      resources: ["agent_config", "agent_memory", "agent_member_data", "agent_group_data"],
      scope: { groupId },
    },
  });

  useEffect(() => {
    if (requestedTab === tab) return;
    const next = new URLSearchParams(searchParams);
    next.delete("tab");
    setSearchParams(next, { replace: true });
  }, [requestedTab, searchParams, setSearchParams, tab]);

  useEffect(() => {
    setArea(menuArea(tab));
    setVisited((current) => current.has(tab) ? current : new Set(current).add(tab));
  }, [tab]);

  useEffect(() => {
    const strip = nav.current;
    const active = strip?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!strip || !active || strip.scrollWidth <= strip.clientWidth) return;
    const distance = active.getBoundingClientRect().left - strip.getBoundingClientRect().left;
    if (distance < 8 || distance + active.offsetWidth > strip.clientWidth - 8) {
      strip.scrollLeft += distance - (strip.clientWidth - active.offsetWidth) / 2;
    }
  }, [tab, groupQuery.data?.groupId]);

  const navigate = (key: string, extra?: Record<string, string>) => {
    if (!AGENT_TAB_KEYS.has(key)) return;
    const next = new URLSearchParams(searchParams);
    if (key === "overview") next.delete("tab"); else next.set("tab", key);
    for (const [name, value] of Object.entries(extra ?? {})) next.set(name, value);
    setSearchParams(next, { replace: true });
  };

  useAgentTabShortcuts((index) => {
    const key = AGENT_NAV_ORDER[index];
    if (key) navigate(key);
  });

  if (groupQuery.error && !groupQuery.data) return <QueryErrorAlert error={groupQuery.error} onRetry={groupQuery.reload} />;
  if (!groupQuery.data) return <AgentPanelFallback />;
  const platform = groupQuery.data.platform;
  const qq = platform === "qq";
  const groupName = groupQuery.data.groupName?.trim() || "未命名群";

  const diagnostics = diagnosticsQuery.data;

  const panels: Record<string, () => React.ReactNode> = {
    overview: () => <AgentCockpit
      phone={!!mobile}
      groupId={groupId}
      groupLabel={`${groupName}（${groupId}）`}
      diagnosticsQuery={diagnosticsQuery}
      autoRefresh={autoRefresh}
      onAutoRefreshChange={(value) => {
        setAutoRefresh(value);
        writeAutoRefresh(value);
      }}
      onNavigate={navigate}
    />,
    config: () => panel(<LazyAgentConfigPanel groupId={groupId} platform={platform} />),
    persona: () => panel(<LazyPersonaPanel groupId={groupId} simulation={qq} />),
    memories: () => panel(<LazyMemoriesPanel groupId={groupId} />),
    profiles: () => panel(<LazyMemberProfilesPanel groupId={groupId} />),
    relations: () => panel(<LazyRelationsPanel groupId={groupId} rosterOnly={!qq} />),
    messages: () => panel(<LazyAgentMessagesPanel key={searchParams.get("messages.hour")} groupId={groupId} />),
    debug: () => panel(<LazyAgentDebugger simulation={qq} groupId={groupId} />),
    prompts: () => panel(<LazyPromptStudio groupId={groupId} simulation={qq} />),
    privacy: () => panel(<LazyPrivacyPanel groupId={groupId} />),
    audit: () => panel(<LazyAgentAuditsPanel groupId={groupId} />),
  };

  const label = (item: { key: string; label: string }) => item.key === "debug" && !qq ? "执行记录" : item.label;
  const current = AGENT_NAV.flatMap((section) => section.items).find((item) => item.key === tab)!;
  const subtitle = `${platformName(platform)} 群 ${groupId} · ${groupQuery.data.memberCount} 名成员`;
  const sections = (close?: () => void) => AGENT_NAV.map((section) => (
    <div key={section.key} className="agent-ws-nav-group" role="group" aria-label={section.label}>
      {section.items.filter((item) => !mobile || menuArea(item.key) === area).map((item) => {
        const badge = navBadge(item.key, diagnostics);
        const active = item.key === tab;
        return (
          <button
            key={item.key}
            type="button"
            role={mobile ? undefined : "tab"}
            id={`agent-ws-tab-${item.key}`}
            aria-selected={mobile ? undefined : active}
            aria-current={mobile && active ? "page" : undefined}
            tabIndex={mobile || active ? 0 : -1}
            aria-controls={`agent-ws-panel-${item.key}`}
            className={`agent-ws-nav-item${active ? " is-active" : ""}`}
            title={shortcutDigit(item.key) ? `${item.hint}（Alt+${shortcutDigit(item.key)}）` : item.hint}
            onClick={() => { close?.(); navigate(item.key); }}
          >
            <span className="agent-ws-nav-icon" aria-hidden="true">{NAV_ICONS[item.key]}</span>
            <span className="agent-ws-nav-label">{label(item)}</span>
            {badge && <span className={`agent-ws-nav-badge is-${badge}`} aria-label={badge === "error" ? "有阻塞" : "需要关注"} />}
          </button>
        );
      })}
    </div>
  ));

  return <>
    {mobile ? <>
      <MobileAgentMenu target={mobile} title={groupName} current={label(current)}>
        {(close) => <>
          <p>{subtitle}</p>
          <AgentViews label="分区" views={[["chat", "对话与记忆"], ["admin", "运行与管理"]]} value={area} onChange={setArea} />
          <nav key={area} className="agent-menu-links" aria-label="切换分区">{sections(close)}</nav>
          <GroupWorkspaceSwitch groupId={groupId} active="agent" compact />
        </>}
      </MobileAgentMenu>
    </> : <div className="agent-context">
      <PageHeader title={groupName} subtitle={subtitle} extra={<GroupWorkspaceSwitch groupId={groupId} active="agent" />} />
      <AgentStatusBar groupId={groupId} diagnosticsQuery={diagnosticsQuery} onNavigate={navigate} compact={tab !== "overview"} />
    </div>}
    <div className="agent-ws">
      {!mobile && <nav className="agent-ws-nav" aria-label="Agent 工作台导航">
        <div ref={nav} role="tablist" aria-label="工作台分区" className="agent-ws-nav-list"
          onKeyDown={(event) => {
            const index = AGENT_NAV_ORDER.indexOf(tab);
            const last = AGENT_NAV_ORDER.length - 1;
            if (event.altKey || event.ctrlKey || event.metaKey) return;
            let target: number;
            switch (event.key) {
              case "ArrowRight": case "ArrowDown": target = index === last ? 0 : index + 1; break;
              case "ArrowLeft": case "ArrowUp": target = index === 0 ? last : index - 1; break;
              case "Home": target = 0; break;
              case "End": target = last; break;
              default: return;
            }
            event.preventDefault();
            nav.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[target]?.focus({ preventScroll: true });
            navigate(AGENT_NAV_ORDER[target]);
          }}>
          {sections()}
        </div>
      </nav>}
      <div className="agent-ws-content">
        {[...visited].filter((key) => key in panels).map((key) => (
          <section
            key={key}
            role={mobile ? "region" : "tabpanel"}
            id={`agent-ws-panel-${key}`}
            aria-labelledby={mobile ? undefined : `agent-ws-tab-${key}`}
            aria-label={mobile && tab === key ? label(current) : undefined}
            hidden={key !== tab}
            className="agent-ws-panel"
          >
            {panels[key]()}
          </section>
        ))}
      </div>
    </div>
  </>;
}
