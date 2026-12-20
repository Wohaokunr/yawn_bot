import { ApartmentOutlined, ArrowRightOutlined, IdcardOutlined, ReadOutlined, ReloadOutlined, SearchOutlined } from "@ant-design/icons";
import { Alert, Button, Empty, Input, Pagination, Skeleton, Space, Tabs } from "antd";
import { useEffect } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { MemoriesPanel } from "./agent-panels/MemoriesPanel";
import { MemberProfilesPanel } from "./agent-panels/MemberProfilesPanel";
import { RelationsPanel } from "./agent-panels/RelationsPanel";
import { api, ApiError } from "./api";
import { useDirectorySearch } from "./directory/components";
import { groupDirectoryLink, groupFiltersToParams, parseGroupFilters, updateParams } from "./directory/directory-meta";
import { PageHeader, QueryErrorAlert, useApiQuery } from "./shared";
import "./guest.css";

interface GuestGroup {
  groupId: string;
  groupName: string | null;
  memberCount: number;
}

const channels = [
  { key: "memories", name: "记忆", icon: <ReadOutlined />, Panel: MemoriesPanel },
  { key: "profiles", name: "成员画像", icon: <IdcardOutlined />, Panel: MemberProfilesPanel },
  { key: "relations", name: "关系边", icon: <ApartmentOutlined />, Panel: RelationsPanel },
];
const GUEST_TABS = new Set(channels.map((item) => item.key));

export function GuestGroupsPage() {
  const [params, setParams] = useSearchParams();
  const { q: term, page } = parseGroupFilters(params);
  const apply = (q: string, nextPage = 1) =>
    setParams(updateParams(new URLSearchParams(), groupFiltersToParams({ q, page: nextPage })), { replace: true });
  const [search, setSearch] = useDirectorySearch(term, apply);
  const groupLink = (id: string, tab: string) => groupDirectoryLink(`/guest/${id}?tab=${tab}`, params);
  const query = useApiQuery({
    queryKey: ["guest-groups", term, page],
    keepPreviousData: false,
    fetcher: (signal) => api<GuestGroup[]>(`/guest/groups?page=${page}&pageSize=20&search=${encodeURIComponent(term)}`, { signal })
      .then((response) => ({ rows: response.data, total: response.meta.total ?? 0 })),
  });
  // 授权收回后，之前打开的最后一页可能已不存在。
  const total = query.data?.total;
  useEffect(() => {
    if (total == null || query.stale) return;
    const last = Math.max(1, Math.ceil(total / 20));
    if (page > last) apply(term, last);
  }, [total, query.stale, page]);
  return <div className="guest-directory">
    <header className="guest-cover">
      <small>YAWNBOT &nbsp; / &nbsp; ARCHIVE</small>
      <h1>群聊档案</h1>
      <p>只读访问 · 仅展示已授权的群聊</p>
    </header>
    <div className="guest-search">
      <h2>可查看群聊 <span>{query.data?.total}</span></h2>
      <Input prefix={<SearchOutlined />} allowClear value={search} placeholder="搜索群名或编号"
        maxLength={120} onChange={(event) => setSearch(event.target.value)} />
      <Button icon={<ReloadOutlined />} aria-label="刷新" onClick={query.reload} loading={query.refreshing} />
    </div>
    {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : !query.data ? <Skeleton active /> : query.data.rows.length ? <div className="guest-catalog">
        {query.data.rows.map((group) => <article key={group.groupId}>
          <Link to={groupLink(group.groupId, "memories")}>
            <span><strong>{group.groupName || "未命名群"}</strong>
              <small>{group.memberCount} 名成员 · 编号 {group.groupId}</small>
            </span><ArrowRightOutlined />
          </Link>
          <div>{channels.map(({ key, icon, name }) => <Link key={key} aria-label={name} to={groupLink(group.groupId, key)}>{icon}{name}</Link>)}</div>
        </article>)}
      </div> : <Empty description={term ? "未找到符合条件的群聊" : "管理员暂未开放任何群聊"} />}
    <Pagination current={page} pageSize={20} total={query.data?.total} hideOnSinglePage showSizeChanger={false} onChange={(value) => apply(term, value)} />
  </div>;
}

export function GuestGroupPage(): React.JSX.Element {
  const { groupId = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const directory = groupDirectoryLink("/guest", searchParams);
  const requestedTab = searchParams.get("tab") ?? "memories";
  const tab = GUEST_TABS.has(requestedTab) ? requestedTab : "memories";

  useEffect(() => {
    if (GUEST_TABS.has(requestedTab)) return;
    const next = new URLSearchParams(searchParams);
    next.set("tab", "memories");
    setSearchParams(next, { replace: true });
  }, [requestedTab, searchParams, setSearchParams]);

  const groupQuery = useApiQuery({
    queryKey: ["guest-group", groupId],
    keepPreviousData: false,
    fetcher: (signal) => api<GuestGroup>("/groups/" + groupId, { signal }).then((r) => r.data)
      .catch((error) => {
        if (error instanceof ApiError && error.status === 403) return null;
        throw error;
      }),
  });
  if (groupQuery.error) return <QueryErrorAlert error={groupQuery.error} onRetry={groupQuery.reload} />;
  if (groupQuery.loading) return <Skeleton active />;
  if (!groupQuery.data) {
    return <>
      <PageHeader title="群聊访问已收回" subtitle="管理员已经取消该群聊的访客授权。" />
      <Alert
        type="warning"
        showIcon
        title="当前访客会话不能再查看这个群聊"
        action={<Link to={directory}><Button size="small">返回可查看群聊</Button></Link>}
      />
    </>;
  }

  const group = groupQuery.data;
  if (group.groupId !== groupId) return <Skeleton active />;
  return <>
    <PageHeader title={group.groupName || "群 " + groupId}
      subtitle={group.memberCount + " 名成员 · 访客只读视图"}
      extra={<Link to={directory}>返回群聊列表</Link>} />
    <Tabs
      destroyOnHidden
      activeKey={tab}
      onChange={(key) => {
        const { q, page } = parseGroupFilters(searchParams);
        setSearchParams(updateParams(new URLSearchParams({ tab: key }), groupFiltersToParams({ q, page })), { replace: true });
      }}
      items={channels.map(({ key, name, icon, Panel }) => ({
        key, label: <Space size={6}>{icon}{name}</Space>, children: <Panel key={groupId} groupId={groupId} readOnly />,
      }))}
    />
  </>;
}

export function isGuestTabAllowed(tab: string | null): boolean {
  return tab === null || GUEST_TABS.has(tab);
}
