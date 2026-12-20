import { SearchOutlined } from "@ant-design/icons";
import { Button, Input, Select, Skeleton, Space, Table, Tag, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useWorkspace } from "../workspace";
import { AdminEmpty, QueryErrorAlert, useApiQuery } from "../shared";
import {
  activeFilterCount,
  ACTIVITY_OPTIONS,
  PLATFORM_OPTIONS,
  parseUserFilters,
  updateParams,
  USER_OVERRIDE_OPTIONS,
  USER_SORT_OPTIONS,
  userFiltersToParams,
  userListQuery,
} from "./directory-meta";
import type { UserFilters } from "./directory-meta";
import { directoryApi } from "./directory-api";
import type { Paged } from "./directory-api";
import {
  PlatformIdentity,
  PlatformLabel,
  BatchBar,
  clickableRow,
  CopyId,
  DirectoryStatusBar,
  FilterResetButton,
  RelativeTime,
  useDirectorySearch,
} from "./components";
import { UserProfileDrawer } from "./UserProfileDrawer";
import type { UserRow, UsersSummary } from "./types";

const { Text } = Typography;
const RESOURCES = ["global_user_feature", "user_affinity", "user_feature", "user_private_agent"];

export function UsersPage(): React.JSX.Element {
  const [params, setParams] = useSearchParams();
  const { platforms } = useWorkspace();
  const single = platforms?.length === 1;
  const filters = parseUserFilters(params);
  if (single) filters.platform = platforms[0];
  const openUser = params.get("user");
  const [selected, setSelected] = useState<UserRow[]>([]);
  // Selections may span pages, but never carry into another platform filter.
  useEffect(() => setSelected([]), [filters.platform]);

  const setFilters = (patch: Partial<UserFilters>, resetPage = true) => {
    const next = { ...filters, ...patch, page: resetPage ? 1 : patch.page ?? filters.page };
    setParams(updateParams(params, userFiltersToParams(next)), { replace: true });
  };
  const [searchText, setSearchText] = useDirectorySearch(filters.q, (q) => setFilters({ q }));
  const setUser = (userId: string | null) => setParams(updateParams(params, { user: userId, "user.tab": null }));

  const query = useApiQuery<Paged<UserRow>>({
    keepPreviousData: false,
    queryKey: ["users", userListQuery(filters)],
    fetcher: (signal) => directoryApi.users(userListQuery(filters), signal),
    invalidation: { resources: RESOURCES },
  });
  const summaryQuery = useApiQuery<UsersSummary>({
    keepPreviousData: false,
    queryKey: ["users-summary", filters.platform],
    fetcher: (signal) => directoryApi.usersSummary(signal, filters.platform),
    invalidation: { resources: RESOURCES },
  });
  const summary = summaryQuery.data;
  const filterCount = activeFilterCount(filters as unknown as Record<string, unknown>, ["q", ...(single ? [] : ["platform"]), "overrides", "activity"]);
  const resetFilters = () => {
    setSearchText("");
    setParams(updateParams(params, userFiltersToParams({ sort: filters.sort })), { replace: true });
  };
  const reloadAll = () => {
    query.reload();
    summaryQuery.reload();
  };

  const columns: ColumnsType<UserRow> = [
    {
      title: "用户",
      render: (_, row) => (
        <div className="dir-entity">
          <PlatformIdentity name={row.nickname || row.userId} platform={row.platform} last={row.lastInteractionAt} />
          <div className="dir-cell-stack">
            <button type="button" className="dir-link dir-entity-name" onClick={() => setUser(row.userId)}>{row.nickname || (row.platform === "qq" ? `QQ ${row.userId}` : `未命名用户 ${row.userId}`)}</button>
            <Space size={6} wrap>
              <PlatformLabel platform={row.platform} />
              <CopyId value={row.userId} label={row.platform === "qq" ? "QQ" : "内部编号"} />
            </Space>
          </div>
        </div>
      ),
    },
    {
      title: "好感",
      width: 130,
      render: (_, row) => (
        <Space size={6}>
          {row.affinityLevel && <Tag color={row.affinity > 0 ? "magenta" : undefined}>{row.affinityLevel}</Tag>}
          <span className="dir-num">{row.affinity}</span>
        </Space>
      ),
    },
    {
      title: "所在群",
      dataIndex: "groupCount",
      width: 90,
      responsive: ["md"],
      render: (value: number) => (value ? <span className="dir-num">{value}</span> : <Tooltip title="只私聊过，或还没在群里说过话"><Text type="secondary">0</Text></Tooltip>),
    },
    {
      title: "单独设置",
      width: 150,
      responsive: ["md"],
      render: (_, row) => {
        if (!row.overrideCount && !row.memberOverrideCount) return <Text type="secondary">无</Text>;
        return (
          <Space size={4} wrap>
            {row.overrideCount > 0 && <Tooltip title="私聊功能的单独设置"><Tag color="orange">私聊 {row.overrideCount}</Tag></Tooltip>}
            {row.memberOverrideCount > 0 && <Tooltip title="在各群被单独设置的条数"><Tag color="purple">群内 {row.memberOverrideCount}</Tag></Tooltip>}
          </Space>
        );
      },
    },
    { title: "最近互动", dataIndex: "lastInteractionAt", width: 120, responsive: ["sm"], render: (value: string | null) => <RelativeTime value={value} /> },
    { title: "首次认识", dataIndex: "firstInteractionAt", width: 120, responsive: ["lg"], render: (value: string | null) => <RelativeTime value={value} empty="—" /> },
  ];

  return (
    <div className="dir-page dir-catalog" data-kind="users">
      <div className="dir-heading">
        <h2>用户</h2>
        <p>查看好感、签到和所在群。私聊功能开关只管私聊，群内权限在对应群组设置。</p>
      </div>
      {summary ? (
        <DirectoryStatusBar
          label="用户状态"
        title={`${summary.total} 位用户`}
          detail={`近 7 天有 ${summary.active7d} 人互动`}
          refreshing={summaryQuery.refreshing || query.refreshing}
          onRefresh={reloadAll}
          metrics={[
            { key: "active", label: "24 小时活跃", value: summary.active24h, active: filters.activity === "24h", onClick: () => setFilters({ activity: filters.activity === "24h" ? "" : "24h" }) },
            { key: "private", label: "私聊单独设置", value: summary.withOverrides, active: filters.overrides === "private", onClick: () => setFilters({ overrides: filters.overrides === "private" ? "" : "private" }) },
            { key: "member", label: "群内单独设置", value: summary.withMemberOverrides, active: filters.overrides === "member", onClick: () => setFilters({ overrides: filters.overrides === "member" ? "" : "member" }) },
            { key: "checkins", label: "今日签到", value: summary.checkinsToday },
            ...(summary.privateAgentPaused ? [{ key: "paused", label: "私聊 Agent 暂停", value: summary.privateAgentPaused, hint: "这些人发过 /退出，或被管理员暂停了自动回复" }] : []),
          ]}
        />
      ) : summaryQuery.error ? null : <Skeleton.Input active block style={{ height: 64 }} />}

      <div className="dir-toolbar" role="search">
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜昵称、编号或完整平台 ID"
          value={searchText}
          onChange={(event) => setSearchText(event.target.value)}
          className="dir-search"
          aria-label="搜昵称或编号"
        />
        {!single && <Select
          value={filters.platform}
          onChange={(platform) => setFilters({ platform })}
          options={PLATFORM_OPTIONS.map((item) => ({ ...item }))}
          className="dir-select"
          aria-label="按平台筛选"
        />}
        <Select value={filters.overrides} onChange={(value) => setFilters({ overrides: value })} options={USER_OVERRIDE_OPTIONS.map((item) => ({ ...item }))} className="dir-select" aria-label="按单独设置筛选" />
        <Select value={filters.activity} onChange={(value) => setFilters({ activity: value })} options={ACTIVITY_OPTIONS} className="dir-select" aria-label="按活跃筛选" />
        <Select
          value={filters.sort}
          onChange={(value) => setFilters({ sort: value })}
          options={USER_SORT_OPTIONS.map((item) => ({ value: item.value, label: `排序：${item.label}` }))}
          className="dir-select"
          aria-label="排序"
        />
        <FilterResetButton count={filterCount} onReset={resetFilters} />
        <span className="dir-count">
          {query.data ? <>共 <b>{query.data.total}</b> 人</> : null}
        </span>
      </div>

      <BatchBar
        count={selected.length}
        platforms={[...new Set(selected.map((row) => row.platform))]}
        noun="用户的私聊功能"
        scope="private"
        onClear={() => setSelected([])}
        onApply={async (feature, override) => {
          await directoryApi.batchUsers(selected.map((row) => row.userId), feature, override);
          reloadAll();
        }}
      />

      <div className="dir-card">
        {query.error && !query.data
          ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
          : (
            <Table
              rowKey="userId"
              loading={query.initialLoading || query.transitioning}
              dataSource={query.data?.rows ?? []}
              columns={columns}
              rowSelection={{ selectedRowKeys: selected.map((row) => row.userId), onChange: (_, rows) => setSelected(rows), preserveSelectedRowKeys: true }}
              rowClassName={(row) => (row.userId === openUser ? "dir-row is-open" : "dir-row")}
              onRow={(row) => clickableRow(() => setUser(row.userId), `打开 ${row.nickname || row.userId} 的档案`) as React.HTMLAttributes<HTMLTableRowElement>}
              locale={{
                emptyText: filterCount
                  ? <AdminEmpty description="没有符合筛选的用户" action={<Button size="small" onClick={resetFilters}>清除筛选</Button>} />
                  : <AdminEmpty description="还没有用户。有人和 Bot 说话后会出现在这里" />,
              }}
              pagination={{
                current: filters.page,
                pageSize: 20,
                total: query.data?.total ?? 0,
                showSizeChanger: false,
                hideOnSinglePage: true,
                showTotal: (total, range) => `${range[0]}-${range[1]} / ${total}`,
                onChange: (page) => setFilters({ page }, false),
              }}
            />
          )}
      </div>
      <UserProfileDrawer userId={openUser} onClose={() => setUser(null)} />
    </div>
  );
}
