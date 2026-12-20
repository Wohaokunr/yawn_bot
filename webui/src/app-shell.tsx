import {
  AppstoreOutlined,
  EyeOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuOutlined,
  MenuUnfoldOutlined,
  SearchOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { useAgentPhone } from "./agent-workspace/AgentSheet";
import { App as AntApp, Breadcrumb, Button, Drawer, Layout, Menu, Popconfirm, Spin, Tag, Tooltip } from "antd";
import type { MenuProps } from "antd";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api, openStatusStream } from "./api";
import type { AuthSessionData } from "./auth-session";
import { CommandPalette } from "./command-palette";
import { clearLocalPrefsFromDom, resetHubStores, useInbox } from "./me/hub-ui";
import { MeHeaderTools } from "./me/MeShellExtras";
import { ADMIN_NAV, allowsPage, homePathForRole, type NavEntry, navForRole, selectedNavKey, USER_NAV, USER_TABBAR_KEYS, USER_TABBAR_LABELS } from "./nav-config";
import { confirmDiscardChanges, type EntityChangeDetail } from "./shared";
import { ThemeToggle } from "./theme";
import { Wordmark } from "./station";
import { groupDirectoryLink } from "./directory/directory-meta";
import { platformField, platformScope, scopeLink, Workspace } from "./workspace";

const { Header, Sider, Content } = Layout;
type MenuItem = Required<MenuProps>["items"][number];

const SIDER_COLLAPSED_KEY = "yawnbot.sider.collapsed";

function menuItems(entries: NavEntry[]): MenuItem[] {
  const groups = new Map<string, NavEntry[]>();
  for (const entry of entries) groups.set(entry.group, [...(groups.get(entry.group) ?? []), entry]);
  const toItem = (entry: NavEntry) => ({ key: entry.key, icon: entry.icon, label: entry.label });
  return [...groups.entries()].flatMap(([label, children]): MenuItem[] => (
    // 空分组名：不加分组标题，免得出现只有一项的“今天”这类分组
    label
      ? [{ type: "group" as const, label, children: children.map(toItem) }]
      : children.map(toItem)
  ));
}

/** 个人账号的侧栏：同一份导航，条目后面带“等你处理”的数字。 */
function userMenuItems(entries: NavEntry[], badges: Record<string, number>): MenuItem[] {
  return menuItems(entries).map((item) => {
    const decorate = (entry: MenuItem): MenuItem => {
      if (!entry || !("key" in entry) || !("label" in entry)) return entry;
      const count = badges[String(entry.key)] ?? 0;
      if (!count) return entry;
      return { ...entry, label: <span className="me-nav-label">{entry.label}<span className="me-nav-badge" aria-label={`${count} 件等你处理`}>{count > 99 ? "99+" : count}</span></span> } as MenuItem;
    };
    if (item && "children" in item && Array.isArray(item.children)) return { ...item, children: item.children.map(decorate) } as MenuItem;
    return decorate(item);
  });
}

/** 只在个人账号登录时挂载：取提醒中心的角标。 */
function UserBadges({ onChange }: { onChange: (badges: Record<string, number>) => void }): null {
  const { inbox } = useInbox();
  useEffect(() => {
    onChange(inbox?.badges ?? {});
  }, [inbox, onChange]);
  return null;
}

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDER_COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

function writeCollapsed(value: boolean): void {
  try {
    window.localStorage.setItem(SIDER_COLLAPSED_KEY, value ? "1" : "0");
  } catch {
    // 隐私模式等场景下无法持久化，忽略即可
  }
}

const BREADCRUMB_LABELS: Record<string, string> = {
  ...Object.fromEntries(ADMIN_NAV.map((entry) => [entry.key.slice(1), entry.label])),
  agent: "群组",
  guest: "可查看群聊",
  me: "我的空间",
};

// 面包屑跟侧栏同一份名字（USER_NAV），不用再维护第二份
const USER_BREADCRUMB_LABELS: Record<string, string> = Object.fromEntries(
  USER_NAV.filter((entry) => entry.key !== "/me").map((entry) => [entry.key.split("/")[2], entry.label]),
);

function breadcrumbItems(pathname: string, search: string, role: AuthSessionData["role"]): { title: React.ReactNode }[] {
  const segments = pathname.split("/").filter(Boolean);
  const params = new URLSearchParams(search);
  const link = (path: string) => groupDirectoryLink(path, params);
  const rootPath = role === "guest" ? link("/guest") : homePathForRole(role);
  const rootTitle = role === "guest" ? "访客视图" : role === "user" ? "我的空间" : "管理台";
  if (role === "user") {
    const items: { title: React.ReactNode }[] = [{ title: <Link to={rootPath}>{rootTitle}</Link> }];
    const sub = segments[1];
    if (sub && USER_BREADCRUMB_LABELS[sub]) {
      items.push({ title: segments[2] ? <Link to={`/me/${sub}`}>{USER_BREADCRUMB_LABELS[sub]}</Link> : USER_BREADCRUMB_LABELS[sub] });
      if (sub === "groups" && segments[2]) items.push({ title: `群 ${segments[2]}` });
    }
    return items;
  }
  const items: { title: React.ReactNode }[] = [{ title: <Link to={rootPath}>{rootTitle}</Link> }];
  if (segments.length === 0) return items;
  const root = segments[0];
  const rootLabel = BREADCRUMB_LABELS[root] ?? root;
  const rootPathForCrumb = root === "agent" || root === "groups" ? link("/groups")
    : role === "guest" ? rootPath : `/${root}`;
  if (root !== "overview" || role === "guest") {
    items.push({ title: segments.length > 1 ? <Link to={rootPathForCrumb}>{rootLabel}</Link> : rootLabel });
  }
  if (segments.length > 1) {
    // Agent 工作台的“群 xxx”可以点回群详情；群详情页本身就是最后一级
    const groupCrumb = `群 ${segments[1]}`;
    items.push({ title: root === "agent" ? <Link to={link(`/groups/${segments[1]}`)}>{groupCrumb}</Link> : groupCrumb });
    if (root === "agent") items.push({ title: "Agent 工作台" });
  }
  return items;
}

export function Shell({
  session,
  onLogout,
}: {
  session: AuthSessionData;
  onLogout: () => void;
}): React.JSX.Element {
  const navigate = useNavigate();
  const location = useLocation();
  const { message } = AntApp.useApp();
  const isGuest = session.role === "guest";
  const compact = useAgentPhone() && /^\/(?:agent\/|groups\/[^/]+\/?$|private-agent(?:\/|$))/.test(location.pathname);
  const [mobileTitle, setMobileTitle] = useState<HTMLDivElement | null>(null);
  const field = platformField(location.pathname);
  const scope = platformScope(session.platforms, field ? new URLSearchParams(location.search).get(field) : "");
  const isUser = session.role === "user";

  const navEntries = useMemo(() => navForRole(session.role).filter((entry) => allowsPage(session, entry.key)), [session]);
  const selected = selectedNavKey(location.pathname, session.role);
  const title = navEntries.find((entry) => entry.key === selected)?.label;
  useEffect(() => {
    const previous = document.title;
    const space = isUser ? "我的空间" : isGuest ? "访客视图" : "管理台";
    document.title = [title, space, "YawnBot"].filter(Boolean).join(" · ");
    return () => { document.title = previous; };
  }, [isUser, isGuest, title]);
  const [badges, setBadges] = useState<Record<string, number>>({});
  // 换账号或退出时清掉上一位的偏好缓存和本机显示设置
  useEffect(() => {
    if (!isUser) return undefined;
    return () => {
      resetHubStores();
      clearLocalPrefsFromDom();
    };
  }, [isUser, session.userId]);
  // 访客和个人账号都没有管理员实时流、群组搜索与“未保存”跟踪
  const limited = isGuest || isUser;
  const canUseAdminStream = !limited && session.capabilities.realtimeAdminStream;
  const [stream, setStream] = useState<"connecting" | "open" | "closed">(
    canUseAdminStream ? "connecting" : "closed",
  );
  const [mobileOpen, setMobileOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [dirtyCount, setDirtyCount] = useState(0);
  const scrollPositions = useRef(new Map<string, number>());
  const crumbs = useMemo(
    () => breadcrumbItems(location.pathname, location.search, session.role),
    [location.pathname, location.search, session.role],
  );
  const scrollKey = useMemo(() => {
    const tab = new URLSearchParams(location.search).get("tab") ?? "";
    return `${location.pathname}?tab=${tab}`;
  }, [location.pathname, location.search]);
  const navItems = useMemo(() => isUser ? userMenuItems(navEntries, badges) : menuItems(navEntries), [badges, isUser, navEntries]);

  const toggleCollapsed = useCallback(() => {
    setCollapsed((current) => {
      writeCollapsed(!current);
      return !current;
    });
  }, []);

  // Ctrl/⌘ + K 全局唤起命令面板
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((current) => !current);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (!canUseAdminStream) {
      setStream("closed");
      return undefined;
    }
    return openStatusStream((payload) => {
      if (payload.type === "snapshot" || payload.type === "overview.updated") {
        window.dispatchEvent(new CustomEvent("yawnbot-overview", { detail: payload.data }));
      }
      if (payload.type === "entity.changed") {
        window.dispatchEvent(new CustomEvent<EntityChangeDetail>("yawnbot-entity-changed", {
          detail: payload.data as EntityChangeDetail,
        }));
      }
    }, setStream);
  }, [canUseAdminStream]);

  useEffect(() => {
    if (isGuest) return undefined;
    const listener = (event: Event) => {
      const detail = (event as CustomEvent<{ count: number }>).detail;
      setDirtyCount(detail?.count ?? 0);
    };
    window.addEventListener("yawnbot-dirty-state", listener);
    return () => window.removeEventListener("yawnbot-dirty-state", listener);
  }, [isGuest]);

  useEffect(() => {
    const region = document.querySelector<HTMLElement>(".app-content-scroll");
    if (!region) return undefined;
    const restore = () => {
      region.scrollTop = scrollPositions.current.get(scrollKey) ?? 0;
    };
    const useAnimationFrame = typeof window.requestAnimationFrame === "function";
    const ticket = useAnimationFrame
      ? window.requestAnimationFrame(restore)
      : window.setTimeout(restore, 0);
    return () => {
      if (useAnimationFrame) window.cancelAnimationFrame(ticket);
      else window.clearTimeout(ticket);
      scrollPositions.current.set(scrollKey, region.scrollTop);
    };
  }, [scrollKey]);

  const canLeave = () => isGuest || confirmDiscardChanges();

  const go = (key: string) => {
    if (!canLeave()) return;
    setMobileOpen(false);
    const returnToDirectory = (key === "/groups" && (location.pathname.startsWith("/groups/") || location.pathname.startsWith("/agent/")))
      || (key === "/guest" && location.pathname.startsWith("/guest/"));
    const target = returnToDirectory ? groupDirectoryLink(key, new URLSearchParams(location.search)) : key;
    navigate(limited ? target : scopeLink(target, scope));
  };

  const logout = async () => {
    if (!canLeave()) return;
    try {
      await api("/auth/logout", { method: "POST" });
    } catch {
      message.error("未能确认退出，请检查连接后重试。");
      return;
    }
    onLogout();
  };

  const paletteButton = (
    <button type="button" className="palette-trigger" onClick={() => { setMobileOpen(false); setPaletteOpen(true); }}
      aria-label={limited ? "搜索页面" : "搜索页面、群组或用户"}>
      <SearchOutlined />
      <span className="palette-trigger-text">{limited ? "搜索页面" : "搜索页面、群组或用户"}</span>
      <kbd className="palette-kbd">Ctrl K</kbd>
    </button>
  );
  const accountTools = <>
    {!compact && <ThemeToggle />}
    {isUser ? (
      // 手机上这是挨着主题切换的纯图标按钮，误触代价是重新输密码，所以先确认一下
      <Popconfirm title="退出登录？" description="这台设备要重新输入密码才能进来。" okText="退出" onConfirm={() => void logout()} placement="bottomRight">
        <Button className="logout-button" icon={<LogoutOutlined />} aria-label="退出登录">
          <span className="logout-text">退出</span>
        </Button>
      </Popconfirm>
    ) : (
      <Tooltip title={isGuest ? "退出访客" : "退出登录"}>
        <Button
          className="logout-button"
          icon={<LogoutOutlined />}
          aria-label={isGuest ? "退出访客" : "退出"}
          onClick={() => void logout()}
        >
          <span className="logout-text">{isGuest ? "退出访客" : "退出"}</span>
        </Button>
      </Tooltip>
    )}
  </>;

  const menu = (
    <Menu
      mode="inline"
      selectedKeys={[selected]}
      onClick={({ key }) => go(String(key))}
      items={navItems}
      className="admin-menu"
    />
  );

  const roleLabel = isGuest ? "访客视图（只读）" : isUser ? `QQ ${session.userId ?? ""}` : "管理员";
  const siderFooter = (
    <div className="sider-footer" aria-hidden="true">
      <span className={`sider-footer-dot${limited ? "" : stream === "open" ? " is-open" : " is-connecting"}`} />
      <span className="sider-footer-text">
        {limited ? roleLabel : `${roleLabel} · ${stream === "open" ? "实时已连接" : "等待实时连接"}`}
      </span>
    </div>
  );
  const brand = (
    <Link className="brand" to={homePathForRole(session.role)} onClick={(e) => { e.preventDefault(); go(homePathForRole(session.role)); }} aria-label="YawnBot 首页"><Wordmark /></Link>
  );

  return (
    <Layout className={`app-layout${isUser ? " has-mobile-tabbar" : ""}`}>
      <Sider
        width={224}
        collapsedWidth={72}
        collapsed={collapsed}
        trigger={null}
        className={`app-sider desktop-sider${collapsed ? " is-collapsed" : ""}`}
      >
        {brand}
        <div className="sider-menu-scroll">{menu}</div>
        {!collapsed && siderFooter}
      </Sider>
      <Drawer
        placement="left"
        size={280}
        open={mobileOpen}
        onClose={() => setMobileOpen(false)}
        className="mobile-nav-drawer"
        extra={compact && accountTools}
        title={<div className="brand drawer-brand"><Wordmark /></div>}
      >
        {compact && paletteButton}
        {menu}
        {siderFooter}
      </Drawer>
      <Layout className="app-main-layout">
        <Header className="app-header">
          <div className="app-header-left">
            <Button
              className="mobile-nav-trigger"
              type="text"
              icon={<MenuOutlined />}
              aria-label="打开导航"
              onClick={() => setMobileOpen(true)}
            />
            {compact ? <div className="mobile-page-title" ref={setMobileTitle} />
              : <span className="mobile-brand" aria-hidden="true"><Wordmark /></span>}
            <Tooltip title={collapsed ? "展开侧栏" : "收起侧栏"}>
              <Button
                className="sider-toggle"
                type="text"
                icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
                aria-label={collapsed ? "展开侧栏" : "收起侧栏"}
                onClick={toggleCollapsed}
              />
            </Tooltip>
            <Breadcrumb className="app-breadcrumb" items={crumbs} />
          </div>
          <div className="app-header-right">
            {compact ? <ThemeToggle /> : paletteButton}
            {isUser && <MeHeaderTools onNavigate={go} />}
            {isGuest ? (
              <Tag color="blue" icon={<EyeOutlined />}>访客 · 只读</Tag>
            ) : isUser ? (
              <Tag className="me-header-tag" icon={<UserOutlined />}>QQ {session.userId}</Tag>
            ) : (
              <Tooltip title={stream === "open" ? "管理台实时推送已连接" : "实时推送断开，正在自动重连；页面数据仍可手动刷新"}>
                <span className={`status-pill${stream === "open" ? " is-open" : ""}`} role="status">
                  <span className="live-dot" />
                  {stream === "open" ? "实时连接" : "正在重连"}
                </span>
              </Tooltip>
            )}
            {!compact && !limited && dirtyCount > 0 && <Tag color="gold">{dirtyCount} 处未保存</Tag>}
            {!compact && accountTools}
          </div>
        </Header>
        <Content className="app-content-shell">
          <div className="app-content-scroll">
            <main className="app-content" key={location.pathname}>
              <Suspense fallback={<div className="route-loading"><Spin size="large" /></div>}>
                <Workspace.Provider value={session}><Outlet context={compact ? mobileTitle : null} /></Workspace.Provider>
              </Suspense>
            </main>
          </div>
        </Content>
      </Layout>
      {isUser && <UserBadges onChange={setBadges} />}
      {isUser && (
        <nav className="mobile-tabbar" aria-label="常用页面">
          {USER_TABBAR_KEYS.map((key) => {
            const entry = USER_NAV.find((item) => item.key === key);
            if (!entry) return null;
            return (
              <button
                key={key}
                type="button"
                className={`mobile-tabbar-item${selected === key ? " is-active" : ""}`}
                aria-current={selected === key ? "page" : undefined}
                onClick={() => go(key)}
              >
                <span className="mobile-tabbar-icon">{entry.icon}{(badges[key] ?? 0) > 0 && <span className="me-tab-dot" aria-hidden="true" />}</span>
                <span>{USER_TABBAR_LABELS[key] ?? entry.label}</span>
              </button>
            );
          })}
          <button
            type="button"
            className={`mobile-tabbar-item${(USER_TABBAR_KEYS as readonly string[]).includes(selected) ? "" : " is-active"}`}
            onClick={() => setMobileOpen(true)}
          >
            <AppstoreOutlined />
            <span>更多</span>
          </button>
        </nav>
      )}
      <CommandPalette
        open={paletteOpen}
        entries={navEntries}
        searchDirectory={!limited}
        platforms={session.platforms}
        platform={scope}
        onClose={() => setPaletteOpen(false)}
        onNavigate={go}
      />
    </Layout>
  );
}
