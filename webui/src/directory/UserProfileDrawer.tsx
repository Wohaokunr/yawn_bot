import { CommentOutlined, HeartOutlined, LockOutlined, TeamOutlined, UserOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Drawer, Empty, Progress, Skeleton, Space, Table, Tabs, Tag, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useState } from "react";
import { AgentSheet, AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { PagedRows } from "../agent-workspace/PagedRows";
import { Link, useSearchParams } from "react-router-dom";
import { QueryErrorAlert, useApiQuery } from "../shared";
import type { FeatureState } from "../types";
import TelegramPrivateAccess from "../telegram-private-access";
import { platformName } from "../workspace";
import { AffinityPanel, PrivateAgentPanel } from "../user-insights";
import { groupDisplayName, parseProfileTab, roleMeta, updateParams } from "./directory-meta";
import { directoryApi } from "./directory-api";
import { CopyId, FeatureTable, RelativeTime, RoleTag } from "./components";
import type { Membership, UserProfile } from "./types";

const { Text } = Typography;

/**
 * 用户档案抽屉：群成员表和用户页共用。
 * 状态在 URL：`user=<用户编号>` 打开，`user.tab=` 记住标签，可直接分享链接。
 * 在群里打开时多一个“本群”标签，直接改这位成员在本群的单独设置。
 */
export function UserProfileDrawer({
  userId,
  groupId,
  onChanged,
  onClose,
}: {
  userId: string | null;
  groupId?: string;
  /** 档案里改了覆盖后通知外层（如群详情的覆盖一览）刷新。 */
  onChanged?: () => void;
  onClose: () => void;
}): React.JSX.Element {
  const phone = useAgentPhone();
  const [params, setParams] = useSearchParams();
  const query = useApiQuery<UserProfile>({
    queryKey: ["user-profile", userId],
    enabled: !!userId,
    keepPreviousData: false,
    fetcher: (signal) => directoryApi.user(userId!, signal),
    invalidation: { resources: ["user_feature", "global_user_feature", "user_affinity"] },
  });
  const profile = query.data?.userId === userId ? query.data : null;
  const membership = groupId ? profile?.memberships.find((item) => item.groupId === groupId) : undefined;
  const name = membership?.groupNickname || profile?.nickname || (profile ? platformName(profile.platform) + " " + userId : "用户档案");
  const changed = () => {
    query.reload();
    onChanged?.();
  };
  const setTab = (next: string) => setParams(updateParams(params, { "user.tab": next }), { replace: true });

  const body = () => {
    if (!profile || !userId) return <div className="dir-profile-pad">
      {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} /> : <Skeleton active avatar />}
    </div>;
    const qq = profile.platform === "qq";
    const tab = parseProfileTab(params.get("user.tab"), !!groupId);
    const active = !qq && tab === "agent" ? "private" : tab;
    const info = <>
      <header className="dir-profile-head">
        <div className="dir-avatar" aria-hidden="true">{name.slice(0, 1)}</div>
        <div className="dir-profile-title">
          <Space size={8} wrap>
            <strong>{name}</strong>
            <Tag>{platformName(profile.platform)}</Tag>
            {membership && <RoleTag role={membership.role} />}
            {membership?.title && <Tag color="magenta">{membership.title}</Tag>}
          </Space>
          <Space size={10} wrap className="dir-profile-sub">
            <CopyId value={profile.userId} label={qq ? "QQ" : "内部编号"} />
            {membership?.groupNickname && profile.nickname && <Text type="secondary">账号昵称 {profile.nickname}</Text>}
            <Text type="secondary">最近互动 <RelativeTime value={profile.lastInteractionAt} /></Text>
          </Space>
        </div>
        {!phone && <Button type="text" onClick={onClose} aria-label="关闭档案">✕</Button>}
      </header>
      <div className="dir-profile-stats">
        <div>
          <span className="sbx-metric-label">好感</span>
          <Space size={6}>
            <Tag color="magenta">{profile.level.name}</Tag>
            <strong>{profile.affinity}</strong>
          </Space>
          <Tooltip title={profile.level.nextLevel ? `距「${profile.level.nextLevel}」还差 ${profile.level.toNext ?? 0}` : "已是最高等级"}>
            <Progress percent={Math.round(profile.level.progress * 100)} size="small" showInfo={false} strokeColor="var(--accent, #e4558a)" />
          </Tooltip>
        </div>
        <div>
          <span className="sbx-metric-label">所在群</span>
          <strong>{profile.groupCount}</strong>
          <Text type="secondary" className="dir-sub">今日签到 {profile.checkedTodayCount} 个群</Text>
        </div>
        <div>
          <span className="sbx-metric-label">单独设置</span>
          <strong>{profile.privateOverrides + profile.memberOverrides}</strong>
          <Text type="secondary" className="dir-sub">私聊 {profile.privateOverrides} · 群内 {profile.memberOverrides}</Text>
        </div>
        <div>
          <span className="sbx-metric-label">首次认识</span>
          <strong><RelativeTime value={profile.firstInteractionAt} empty="—" /></strong>
        </div>
      </div>
    </>;
    const tabs = [
      ...(groupId ? [{
        key: "group",
        label: <span><TeamOutlined /> 本群</span>,
        children: membership
          ? <GroupMemberFeatures groupId={groupId} userId={userId} membership={membership} onChanged={changed} />
          : <Empty description="这位用户不在本群的成员记录里" />,
      }] : []),
      {
        key: "groups",
        label: <span><UserOutlined /> 所在群 {profile.groupCount}</span>,
        children: <MembershipTable userId={userId} memberships={profile.memberships} onChanged={changed} />,
      },
      { key: "private", label: <span><LockOutlined /> 私聊功能</span>, children: <>
        {profile.platform === "telegram" && <TelegramPrivateAccess directoryId={userId} />}
        <PrivateFeatures userId={userId} onChanged={changed} />
      </> },
      { key: "affinity", label: <span><HeartOutlined /> 好感与签到</span>, children: <AffinityPanel key={userId} userId={userId} /> },
      ...(qq ? [{ key: "agent", label: <span><CommentOutlined /> 私聊 Agent</span>, children: <PrivateAgentPanel userId={userId} /> }] : []),
    ];
    if (phone) {
      const titles: Record<string, string> = { group: "本群权限", groups: "所在群", private: "私聊功能", affinity: "好感与签到", agent: "私聊 Agent" };
      const view = params.get("user.tab") === "about" ? "about" : active;
      return <>
        <AgentViews label="档案内容" views={[["about", "基本资料"], ...tabs.map(({ key }) => [key, titles[key]])]}
          value={view} onChange={setTab} />
        {view === "about" ? info : tabs.find((item) => item.key === view)?.children}
      </>;
    }
    return <div className="dir-profile">
      {info}
      <Tabs className="dir-profile-tabs" activeKey={active} onChange={setTab} destroyOnHidden items={tabs} />
    </div>;
  };

  if (phone) return <AgentSheet open={!!userId} title={name} onClose={onClose} className="dir-profile-sheet">
    {body()}
  </AgentSheet>;
  return <Drawer open={!!userId} size={760} onClose={onClose} destroyOnHidden closable={!profile} styles={{ body: { padding: 0 } }}>
    {body()}
  </Drawer>;
}

function GroupMemberFeatures({
  groupId,
  userId,
  membership,
  onChanged,
}: {
  groupId: string;
  userId: string;
  membership: Membership;
  onChanged: () => void;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const query = useApiQuery<FeatureState[]>({
    keepPreviousData: false,
    queryKey: ["member-features", groupId, userId],
    fetcher: (signal) => directoryApi.memberFeatures(groupId, userId, signal),
    invalidation: { resources: ["user_feature", "group_feature", "agent_config"], scope: { groupId } },
  });
  if (query.error && !query.data) return <QueryErrorAlert error={query.error} onRetry={query.reload} />;
  if (!query.data) return <Skeleton active />;
  return (
    <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
      <div className="dir-membership-facts">
        <span>入群 <RelativeTime value={membership.firstSeenAt} empty="—" /></span>
        <span>最近出现 <RelativeTime value={membership.lastSeenAt} /></span>
        <span>{membership.streakDays > 0 ? `连签 ${membership.streakDays} 天` : "没在连签"} · {membership.checkedToday ? "今日已签" : "今日未签"}</span>
        <span>群好感 {membership.groupAffinity}</span>
      </div>
      <FeatureTable
        compact
        rows={query.data}
        emptyHint="全部跟随群设置"
        resetLabel="全部跟随群设置"
        resetHint="清掉这位成员在本群的所有单独设置。"
        onChange={async (feature, override) => {
          const row = await directoryApi.setMemberFeature(groupId, userId, feature, override);
          query.reload();
          onChanged();
          message.success(`「${row.name}」已更新`);
        }}
        onReset={async () => {
          const result = await directoryApi.resetMemberFeatures(groupId, userId);
          message.success(result.removed ? `已清掉 ${result.removed} 项` : "没有单独设置");
          query.reload();
          onChanged();
        }}
      />
    </Space>
  );
}

function MembershipTable({ userId, memberships, onChanged }: { userId: string; memberships: Membership[]; onChanged: () => void }): React.JSX.Element {
  const phone = useAgentPhone();
  const [selected, setSelected] = useState("");
  const current = memberships.find((row) => row.groupId === selected);
  if (memberships.length === 0) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没在任何群里出现过，可能只私聊过" />;
  }
  if (phone) return <>
    <PagedRows rows={memberships}>{(rows) => <ul className="dir-feature-list">
      {rows.map((row) => <li key={row.groupId}>
        <button type="button" className="dir-member-item" onClick={() => setSelected(row.groupId)}>
          <strong>{groupDisplayName(row)}</strong>
          <span>{roleMeta(row.role).label} · {row.overrideCount} 项例外{!row.agentEnabled && " · Agent 关闭"}</span>
        </button>
      </li>)}
    </ul>}</PagedRows>
    <AgentSheet open={!!current} title={current && groupDisplayName(current)} onClose={() => setSelected("")}>
      {current && <>
        <GroupMemberFeatures membership={current} groupId={current.groupId} userId={userId} onChanged={onChanged} />
        <Link className="dir-group-link" to={`/groups/${current.groupId}?group.tab=members&user=${userId}`}>前往群成员列表</Link>
      </>}
    </AgentSheet>
  </>;
  const columns: ColumnsType<Membership> = [
    {
      title: "群",
      render: (_, row) => (
        <div className="dir-cell-stack">
          <Space size={6} wrap>
            <Link to={`/groups/${row.groupId}?group.tab=members&user=${userId}`}>{groupDisplayName(row)}</Link>
            {row.role !== "member" && <RoleTag role={row.role} />}
            {!row.agentEnabled && <Tooltip title="这个群的 Agent 关着"><Tag className="dir-mini-tag">Agent 关</Tag></Tooltip>}
          </Space>
          <Text type="secondary" className="dir-sub">{row.groupNickname ? `群名片 ${row.groupNickname} · ` : ""}最近 <RelativeTime value={row.lastSeenAt} /></Text>
        </div>
      ),
    },
    {
      title: "签到",
      width: 120,
      render: (_, row) => (
        <div className="dir-cell-stack">
          <span>{row.streakDays > 0 ? `连签 ${row.streakDays}` : <Text type="secondary">—</Text>}</span>
          <Text type="secondary" className="dir-sub">{row.checkedToday ? "今日已签" : "今日未签"}</Text>
        </div>
      ),
    },
    { title: "群好感", dataIndex: "groupAffinity", width: 72, responsive: ["sm"] },
    { title: "单独设置", dataIndex: "overrideCount", width: 90, render: (value: number) => (value ? <Tag color="purple">{value} 项</Tag> : <Text type="secondary">无</Text>) },
  ];
  return (
    <Table
      rowKey="groupId"
      size="small"
      pagination={memberships.length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
      dataSource={memberships}
      columns={columns}
      expandable={{
        expandedRowRender: (row) => <GroupMemberFeatures membership={row} groupId={row.groupId} userId={userId} onChanged={onChanged} />,
        rowExpandable: () => true,
        expandRowByClick: false,
      }}
    />
  );
}

function PrivateFeatures({ userId, onChanged }: { userId: string; onChanged: () => void }): React.JSX.Element {
  const { message } = AntApp.useApp();
  const query = useApiQuery<FeatureState[]>({
    keepPreviousData: false,
    queryKey: ["user-features", userId],
    fetcher: (signal) => directoryApi.userFeatures(userId, signal),
    invalidation: { resources: ["global_user_feature"] },
  });
  if (query.error && !query.data) return <QueryErrorAlert error={query.error} onRetry={query.reload} />;
  if (!query.data) return <Skeleton active />;
  return (
    <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
      <Alert
        type="info"
        showIcon
        title="这里的开关只在私聊里生效"
        description="群内权限请在「所在群」中选择对应群组设置。"
      />
      <FeatureTable
        compact
        rows={query.data}
        onChange={async (feature, override) => {
          await directoryApi.setUserFeature(userId, feature, override);
          message.success("私聊功能已更新");
          query.reload();
          onChanged();
        }}
        onReset={async () => {
          const changed = query.data!.filter((row) => row.override !== null);
          for (const row of changed) await directoryApi.setUserFeature(userId, row.key, null);
          message.success(`已恢复 ${changed.length} 项`);
          query.reload();
          onChanged();
        }}
        resetHint="私聊里的所有功能回到默认开启。"
      />
    </Space>
  );
}
