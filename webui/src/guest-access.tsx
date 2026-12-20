import {
  KeyOutlined,
  SafetyCertificateOutlined,
  TeamOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App as AntdApp,
  Button,
  Card,
  Flex,
  Input,
  Modal,
  Popconfirm,
  Space,
  Switch,
  Empty,
  Segmented,
  Skeleton,
  Tag,
  Typography,
} from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { platformName, platformScope, scopeLink, useWorkspace } from "./workspace";
import { PlatformIdentity, PlatformLabel } from "./directory/components";
import { useState } from "react";
import { api } from "./api";
import { formatTime, PageHeader, QueryErrorAlert, TablePagination, useApiQuery } from "./shared";

const { Paragraph, Text, Title } = Typography;

interface GuestAccessPolicy {
  enabled: boolean;
  credentialConfigured: boolean;
  credentialVersion: number;
  authorizedGroupCount: number;
  updatedAt?: string | null;
}

interface GuestAccessCredential extends GuestAccessPolicy {
  credential: string;
}

interface GuestAccessGroup {
  groupId: string;
  groupName: string | null;
  platform: string;
  lastActiveAt: string | null;
  memberCount: number;
  guestAllowed: boolean;
}

export function GuestAccessPage(): React.JSX.Element {
  const { message } = AntdApp.useApp();
  const [page, setPage] = useState(1);
  const [params, setParams] = useSearchParams();
  const { platforms = [] } = useWorkspace();
  const platform = platformScope(platforms, params.get("platform"));
  const specific = params.get("groupId");
  const search = params.get("group") ?? "";
  const allowedFilter = params.get("allowed") ?? "";
  const filter = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    if (key === "group") next.delete("groupId");
    setParams(next, { replace: true });
    setPage(1);
  };
  const loginUrl = new URL("/webui/?login=guest", window.location.origin).href;
  const [policySaving, setPolicySaving] = useState(false);
  const [credentialSaving, setCredentialSaving] = useState(false);
  const [savingGroup, setSavingGroup] = useState("");
  const [oneTimeCredential, setOneTimeCredential] = useState("");

  const policy = useApiQuery({
    queryKey: ["guest-access"],
    invalidation: { resources: ["guest_access"] },
    fetcher: (signal) => api<GuestAccessPolicy>("/guest-access", { signal }).then((r) => r.data),
  });

  const groups = useApiQuery({
    queryKey: ["guest-access-groups", page, platform, allowedFilter, specific, search],
    keepPreviousData: false,
    invalidation: { resources: ["guest_access"] },
    fetcher: async (signal) => {
      const query = new URLSearchParams({ page: String(page), search });
      if (platform) query.set("platform", platform);
      if (allowedFilter) query.set("allowed", allowedFilter);
      if (specific) query.set("groupId", specific);
      const { data, meta } = await api<GuestAccessGroup[]>("/guest-access/groups?" + query, { signal });
      return { rows: data, total: meta.total ?? 0 };
    },
  });

  const setEnabled = async (enabled: boolean) => {
    setPolicySaving(true);
    try {
      await api<GuestAccessPolicy>("/guest-access", {
        method: "PATCH",
        body: JSON.stringify({ enabled }),
      });
      void message.success(enabled ? "访客登录已开启" : "访客登录已关闭，旧会话已失效");
      policy.reload();
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "保存访客策略失败");
    } finally {
      setPolicySaving(false);
    }
  };

  const rotateCredential = async () => {
    setCredentialSaving(true);
    try {
      const { data } = await api<GuestAccessCredential>("/guest-access/credential", { method: "POST" });
      setOneTimeCredential(data.credential);
      policy.reload();
      void message.success(data.credentialVersion > 1 ? "访问码已轮换，旧访客会话已失效" : "访客访问码已生成");
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "生成访问码失败");
    } finally {
      setCredentialSaving(false);
    }
  };

  const setGroupAllowed = async (groupId: string, allowed: boolean) => {
    setSavingGroup(groupId);
    try {
      await api(`/guest-access/groups/${groupId}`, {
        method: "PATCH",
        body: JSON.stringify({ allowed }),
      });
      if (allowedFilter && page > 1 && groups.data?.rows.length === 1) setPage(page - 1);
      else groups.reload();
      policy.reload();
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "修改群授权失败");
    } finally {
      setSavingGroup("");
    }
  };

  const current = policy.data;

  return <>
    <PageHeader
      title="访客访问"
      subtitle="访客可以查阅所选群的记忆、成员画像和关系。访问码与运维凭据分开管理。"
      onRefresh={() => { policy.reload(); groups.reload(); }}
      refreshing={policy.refreshing || groups.refreshing}
      status={current && (
        <Tag color={current.enabled ? "green" : "default"}>
          {current.enabled ? "访客登录已开启" : "访客登录已关闭"}
        </Tag>
      )}
    />

    {policy.error && !policy.data
      ? <QueryErrorAlert error={policy.error} onRetry={policy.reload} />
      : <div className="guest-access-grid">
        <Card className="guest-access-policy-card">
          <Flex justify="space-between" align="flex-start" gap={20} wrap>
            <Space direction="vertical" size={6}>
              <Space>
                <SafetyCertificateOutlined />
                <Title level={4} style={{ margin: 0 }}>访问总开关</Title>
              </Space>
              <Text type="secondary">
                关闭将撤销全部访客会话。重新开启后，访客需要再次登录。
              </Text>
              <Space wrap>
                <Tag>凭据版本 v{current?.credentialVersion ?? 0}</Tag>
                <Tag color="blue">已开放 {current?.authorizedGroupCount ?? 0} 个群</Tag>
                <Text type="secondary">最近修改 {formatTime(current?.updatedAt)}</Text>
              </Space>
            </Space>
            {current?.enabled ? (
              <Popconfirm
                title="关闭访客登录？"
                description="现有访客会话会立即失效。"
                okText="关闭并撤销会话"
                cancelText="取消"
                onConfirm={() => void setEnabled(false)}
              >
                <Switch checked loading={policySaving} checkedChildren="开启" unCheckedChildren="关闭" />
              </Popconfirm>
            ) : (
              <Switch
                checked={false}
                loading={policySaving}
                checkedChildren="开启"
                unCheckedChildren="关闭"
                onChange={() => void setEnabled(true)}
              />
            )}
          </Flex>
        </Card>

        <Card className="guest-access-credential-card">
          <Space direction="vertical" size="middle" style={{ width: "100%" }}>
            <Space>
              <KeyOutlined />
              <Title level={4} style={{ margin: 0 }}>访客访问码</Title>
              <Tag color={current?.credentialConfigured ? "green" : "orange"}>
                {current?.credentialConfigured ? "已配置" : "尚未生成"}
              </Tag>
            </Space>
            <Paragraph type="secondary" style={{ marginBottom: 0 }}>
              访问码只显示一次。登录链接不含访问码，请将两者分开提供给访客。
            </Paragraph>
            {current?.enabled && current.credentialConfigured && (
              <Text copyable={{ text: loginUrl, tooltips: ["复制访客登录链接", "已复制"] }}>访客登录链接</Text>
            )}
            {current?.credentialConfigured ? (
              <Popconfirm
                title="轮换访客访问码？"
                description="旧访问码与现有访客会话将立即失效。"
                okText="确认轮换"
                cancelText="取消"
                onConfirm={() => void rotateCredential()}
              >
                <Button icon={<KeyOutlined />} loading={credentialSaving}>轮换访问码</Button>
              </Popconfirm>
            ) : (
              <Button type="primary" icon={<KeyOutlined />} loading={credentialSaving} onClick={() => void rotateCredential()}>
                生成访问码
              </Button>
            )}
          </Space>
        </Card>
      </div>}

    <Card
      className="guest-group-settings"
      title={<Space><TeamOutlined />开放群聊</Space>}
      extra={(
        <Input.Search
          key={specific || search}
          defaultValue={specific || search}
          aria-label="搜索授权群"
          maxLength={120}
          placeholder="搜索群名或编号"
          allowClear
          onSearch={(value) => filter("group", value.trim())}
        />
      )}
    >
      <Flex justify="space-between" align="center" gap={10} wrap>
        {platforms.length > 1 && <Segmented aria-label="授权平台" value={platform}
          onChange={(value) => filter("platform", String(value))}
          options={[{ label: "全部", value: "" }, ...platforms.map((value) => ({ value, label: platformName(value) }))]} />}
        <Segmented aria-label="开放状态" value={allowedFilter} onChange={(value) => filter("allowed", String(value))}
          options={[{ label: "全部群", value: "" }, { label: "已开放", value: "true" }, { label: "未开放", value: "false" }]} />
        {specific && <Button type="link" size="small" onClick={() => filter("group", "")}>取消指定群</Button>}
      </Flex>
      {groups.error ? <QueryErrorAlert error={groups.error} onRetry={groups.reload} />
        : !groups.data ? <Skeleton active /> : groups.data.rows.length === 0 ? <Empty description="没有符合条件的群聊" />
        : <div className="grant-list">
          {groups.data.rows.map((row) => <article key={row.groupId}>
            <Link to={scopeLink("/groups/" + row.groupId, platform)}>
              <PlatformIdentity platform={row.platform} name={row.groupName || row.groupId} last={row.lastActiveAt} />
              <span><strong>{row.groupName || "未命名群"}</strong>
                <small><PlatformLabel platform={row.platform} /> · {row.groupId} · {row.memberCount} 人</small>
              </span>
            </Link>
            <time>最近活跃 {formatTime(row.lastActiveAt)}</time>
            <div>{current?.enabled && row.guestAllowed &&
              <Text copyable={{
                text: new URL(`/webui/guest/${row.groupId}?login=guest`, loginUrl).href,
                tooltips: ["复制此群访客链接", "已复制"],
              }}>访客链接</Text>}</div>
            <Switch aria-label={"允许访客查看 " + (row.groupName || row.groupId)}
              checkedChildren="开放" unCheckedChildren="关闭" disabled={!!savingGroup || groups.stale}
              checked={row.guestAllowed} loading={savingGroup === row.groupId}
              onChange={(checked) => void setGroupAllowed(row.groupId, checked)} />
          </article>)}
          <TablePagination current={page} total={groups.data.total} onChange={setPage} />
        </div>}
    </Card>

    <Modal
      open={Boolean(oneTimeCredential)}
      title="访客访问码已生成"
      okText="我已保存"
      cancelButtonProps={{ style: { display: "none" } }}
      closable={false}
      maskClosable={false}
      onOk={() => setOneTimeCredential("")}
    >
      <Alert
        type="warning"
        showIcon
        message="此访问码只显示这一次"
        description="关闭窗口后无法从数据库恢复明文；遗失时请直接轮换新访问码。"
      />
      <Paragraph className="guest-access-one-time-code" copyable={{ text: oneTimeCredential }}>
        {oneTimeCredential}
      </Paragraph>
    </Modal>
  </>;
}
