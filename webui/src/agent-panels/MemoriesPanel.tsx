import {
  Alert, App as AntApp, Button, Card, Col, Drawer, Form, Input, InputNumber,
  Empty, Pagination, Popconfirm, Row, Select, Skeleton, Space, Statistic, Tag, Typography,
} from "antd";
import { ArrowRightOutlined, SearchOutlined } from "@ant-design/icons";
import { AgentSheet } from "../agent-workspace/AgentSheet";
import { useAgentPage } from "../agent-workspace/PagedRows";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import {
  DangerActionButton, formatTime, QueryErrorAlert, useApiQuery,
} from "../shared";
import type { AgentMemoryStatus, MemoryItem } from "../types";
import { MemberPicker } from "../relations/MemberPicker";
import { useDebouncedValue } from "../directory/components";
import { MEMORY_TYPE_META, memoryTypeLabel, profileKeyLabel } from "../agent-meta";
import "./memories.css";
import { MemoryEditDrawer, type MemoryFormValues } from "./MemoryEditDrawer";

const { Text, Paragraph } = Typography;

function memorySourceLabel(kind: string): string {
  if (kind === "manual") return "手工";
  if (kind === "agent") return "本人自述";
  return "自动";
}

const visibilityLabels: Record<string, string> = { public: "公开", group: "本群可见", telegram_group: "本群可见", private: "仅本人", internal: "内部" };
const memoryTypes = Object.entries(MEMORY_TYPE_META).map(([value, { label }]) => ({ value, label }));

export function MemoriesPanel({ groupId, readOnly = false, subject }: {
  groupId: string;
  readOnly?: boolean;
  subject?: string;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [searchParams, setSearchParams] = useSearchParams();
  const { phone, page, pageSize, setPage } = useAgentPage();
  const [detailId, setDetailId] = useState<string>();
  const [maintenance, setMaintenance] = useState(false);
  const [search, setSearch] = useState("");
  const [type, setType] = useState("");
  const term = useDebouncedValue(search.trim());
  const manageGroup = !readOnly && !subject;
  const [editing, setEditing] = useState<MemoryItem | null>(null);
  const [creating, setCreating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [createForm] = Form.useForm();

  const query = useApiQuery({
    queryKey: ["agent-memories", groupId, subject, page, pageSize, term, type, readOnly],
    keepPreviousData: false,
    fetcher: (signal) => api<MemoryItem[]>(
      `/agent/groups/${groupId}/memories?page=${page}&pageSize=${pageSize}&search=${encodeURIComponent(term)}`
      + (type ? `&type=${type}` : "") + (subject ? `&subjectUserId=${encodeURIComponent(subject)}&portraitOnly=true` : ""),
      { signal },
    ).then((r) => ({ rows: r.data, total: r.meta.total ?? 0, platform: r.meta.platform })),
    invalidation: {
      resources: ["agent_memory", "agent_member_data", "agent_group_data"],
      scope: { groupId },
    },
  });
  const statusQuery = useApiQuery({
    queryKey: ["agent-memory-status", groupId, manageGroup],
    fetcher: (signal) => !manageGroup
      ? Promise.resolve(null)
      : api<AgentMemoryStatus>(`/agent/groups/${groupId}/memories/status`, { signal }).then((r) => r.data),
    invalidation: {
      resources: ["agent_memory", "agent_member_data", "agent_group_data"],
      scope: { groupId },
    },
  });
  const status = statusQuery.data;
  const platform = readOnly || query.stale ? undefined : query.data?.platform;
  const telegram = platform === "telegram";
  const platformTag = telegram ? <Tag color="blue">Telegram</Tag> : platform === "qq" ? <Tag>QQ</Tag> : null;

  const openProfile = (userId: string): void => {
    const next = new URLSearchParams(searchParams);
    setDetailId(undefined);
    next.set("tab", "profiles");
    next.set("profiles.userId", userId);
    setSearchParams(next, { replace: true });
  };
  const remove = async (id: string) => {
    if (readOnly || query.stale) return;
    try {
      await api(`/agent/groups/${groupId}/memories/${id}`, { method: "DELETE" });
      setDetailId(undefined);
      if (page > 1 && query.data?.rows.length === 1) setPage(page - 1);
      message.success("记忆已删除");
      query.reload();
    } catch (error) {
      message.error((error as Error).message);
    }
  };
  const removeMember = async (userId: string) => {
    if (readOnly || query.stale) return;
    try {
      const result = await api<{ deleted: number }>(`/agent/groups/${groupId}/members/${userId}/data`, { method: "DELETE" });
      message.success(`已清理 ${result.data.deleted} 条成员数据`);
      query.reload();
    } catch (error) {
      message.error((error as Error).message);
    }
  };
  const removeGroup = async () => {
    if (readOnly || query.stale) return;
    try {
      const result = await api<{ deleted: number }>(`/agent/groups/${groupId}/data`, { method: "DELETE" });
      setMaintenance(false);
      setPage(1);
      message.success(`已清理 ${result.data.deleted} 条群 Agent 数据`);
      query.reload();
    } catch (error) {
      message.error((error as Error).message);
    }
  };
  const exportData = async () => {
    if (readOnly || query.stale) return;
    try {
      const result = await api(`/agent/groups/${groupId}/memories/export`);
      const blob = new Blob([JSON.stringify(result.data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `yawnbot-agent-${groupId}.json`;
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      message.error((error as Error).message);
    }
  };
  const compact = async () => {
    if (readOnly || query.stale) return;
    try {
      await api(`/agent/groups/${groupId}/memories/compact`, { method: "POST" });
      message.success("整理已在后台启动，完成后这里会自动刷新");
      setTimeout(() => { statusQuery.reload(); query.reload(); }, 8000);
    } catch (error) {
      message.error((error as Error).message);
    }
  };
  const rebuild = async () => {
    if (readOnly || query.stale) return;
    try {
      await api(`/agent/groups/${groupId}/memories/rebuild`, { method: "POST" });
      message.success("派生记忆重建已启动，手工记忆会保留");
      setTimeout(() => { statusQuery.reload(); query.reload(); }, 3000);
    } catch (error) {
      message.error((error as Error).message);
    }
  };
  const openEdit = (row: MemoryItem) => { if (!readOnly && !query.stale) setEditing(row); };
  const saveEdit = async (values: MemoryFormValues) => {
    if (readOnly || !editing || query.stale) return;
    setSaving(true);
    try {
      await api<MemoryItem>(`/agent/groups/${groupId}/memories/${editing.id}`, { method: "PUT", body: JSON.stringify({ ...values, version: editing.version ?? null }) });
      message.success("记忆已更新");
      setEditing(null);
      query.reload();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) { message.warning(error.message); query.reload(); setEditing(null); } else message.error((error as Error).message);
    } finally { setSaving(false); }
  };
  const saveCreate = async (values: MemoryFormValues & { type: string; key: string; subjectUserId?: number | string }) => {
    if (readOnly || query.stale) return;
    setSaving(true);
    try {
      await api<MemoryItem>(`/agent/groups/${groupId}/memories`, { method: "POST", body: JSON.stringify(values) });
      message.success("记忆已新增");
      setCreating(false);
      createForm.resetFields();
      query.reload();
      statusQuery.reload();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) message.warning(error.message);
      else message.error((error as Error).message);
    } finally { setSaving(false); }
  };

  const rows = query.data?.rows ?? [];
  const total = query.data?.total;
  const detail = rows.find((item) => item.id === detailId);
  const disabled = query.stale || !query.data || !!query.error;

  const metrics = (
      <Row gutter={[12, 12]} className="section-row">
        <Col xs={12} md={6}><Card size="small"><Statistic title="有效记忆" value={status?.total ?? "—"} suffix="条" /></Card></Col>
        <Col xs={12} md={6}><Card size="small"><Statistic title="待整理消息" value={status?.pendingMessages ?? "—"} suffix="条" /></Card></Col>
        <Col xs={24} md={12}><Card size="small"><div className="ag-stat-line">
          <Space wrap size={[8, 8]}>{Object.entries(status?.countsByType ?? {}).map(([type, count]) => <Tag key={type} color={MEMORY_TYPE_META[type]?.color}>{memoryTypeLabel(type)} × {count}</Tag>)}</Space>
          <Text type="secondary">最后成功：{status?.lastSuccessAt ? formatTime(status.lastSuccessAt) : "尚未整理"}</Text>
          {status?.accessTotal !== undefined && <Text type="secondary">累计召回 {status.accessTotal} 次 · 被用到过 {status.accessedMemories ?? 0} 条 · 周摘要 {status.weeklySummaries ?? 0} 条 · 7 天内到期 {status.expiringWithin7Days ?? 0} 条</Text>}
        </div></Card></Col>
      </Row>
  );
  return <>
    {manageGroup && <>
      {!phone && metrics}
      {status && !status.runtimeEnabled && <Alert type="info" showIcon title="Agent 总开关已关闭，自动记忆已暂停" description="新群消息不会进入 Agent 记忆采集，定时整理也不会运行；已有记忆仍可查看、导出或手工维护。" className="section-alert" />}
      {status?.lastError && <Alert type="error" showIcon closable title={`最近整理失败（连续 ${status.consecutiveFailures} 次）`} description={status.lastError} className="section-alert" />}
      {status?.rebuildRequired && <Alert type="warning" showIcon title="派生记忆正在重建" description="系统会按连续批次处理保留期内原始消息；手工记忆不会被覆盖。" className="section-alert" />}
    </>}
    <section className="memory-archive">
      <header>
        <h3>{subject ? "成员记忆" : readOnly ? "公开记忆" : "群记忆"} <span>{total ?? "—"}</span> {platformTag}</h3>
        {manageGroup && <>
          <Button type="primary" disabled={disabled} onClick={() => { setCreating(true); createForm.resetFields(); }}>新增记忆</Button>
          <Button onClick={() => setMaintenance(true)}>管理</Button>
        </>}
      </header>
      {manageGroup && <AgentSheet open={maintenance} title="记忆管理" onClose={() => setMaintenance(false)}>
        {phone && metrics}
        <Space wrap>
          <Button disabled={disabled} onClick={exportData}>导出 JSON</Button>
          <Popconfirm title="立即整理本群记忆？" description="包含模型摘要，将在后台运行数十秒。" onConfirm={compact}>
            <Button loading={status?.inFlight} disabled={disabled}>立即整理</Button>
          </Popconfirm>
          <Popconfirm title="重建全部自动派生记忆？" description="保留手工记忆，清除自动摘要、画像和关系后从短期消息重新生成。" onConfirm={rebuild}>
            <Button disabled={disabled}>重建派生记忆</Button>
          </Popconfirm>
          <Popconfirm title="清理整个群的消息、记忆、关系和媒体缓存？" description="此操作还会重置上下文游标，且不可撤销。" onConfirm={removeGroup}>
            <DangerActionButton disabled={disabled}>清理全群 Agent 数据</DangerActionButton>
          </Popconfirm>
        </Space>
      </AgentSheet>}
      <div className="memory-filters">
        <Input prefix={<SearchOutlined />} placeholder={phone ? "标题或内容" : "搜索标题或内容"} allowClear maxLength={120} aria-label="搜索记忆"
          value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
        <Select aria-label="记忆类型" value={type} options={[{ value: "", label: "全部类型" }, ...memoryTypes.filter(({ value }) => !subject || value !== "summary")]}
          onChange={(value) => { setType(value); setPage(1); }} />
      </div>
      {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
        : !query.data ? <Skeleton active />
        : rows.length ? <div className="memory-grid">
          {rows.map((row) => <button key={row.id} type="button" onClick={() => setDetailId(row.id)}>
            <strong>{profileKeyLabel(row.key)} <ArrowRightOutlined /></strong>
            <span className="memory-brief">{row.content}</span>
            <footer>
              <span>{memoryTypeLabel(row.type)}{!subject && row.subjectUserId && ` · ${row.subjectUserId}`}</span>
              <time>{formatTime(row.updatedAt).slice(0, 10)}</time>
            </footer>
          </button>)}
        </div> : <Empty description={term || type ? "没有符合筛选条件的记忆" : "暂无记忆"} />}
      <Pagination current={page} pageSize={pageSize} simple={phone} total={total} hideOnSinglePage showSizeChanger={false} onChange={setPage} />
      {subject && !readOnly && <Popconfirm title={`清理成员 ${subject} 的全部 Agent 数据？`} onConfirm={() => removeMember(subject)}>
        <DangerActionButton disabled={disabled || !total}>清理该成员的 Agent 数据</DangerActionButton>
      </Popconfirm>}
    </section>
    <AgentSheet open={!!detail} title={detail ? profileKeyLabel(detail.key) : "记忆详情"} onClose={() => setDetailId(undefined)}
      extra={!readOnly && detail && <Button type="primary" disabled={disabled} onClick={() => openEdit(detail)}>编辑</Button>}>
      {detail && <div className="memory-reading">
        <Space wrap>
          <Tag color={MEMORY_TYPE_META[detail.type]?.color}>{memoryTypeLabel(detail.type)}</Tag>
          {detail.subjectUserId && !subject && !readOnly
            ? <Button type="link" onClick={() => openProfile(detail.subjectUserId!)}>成员 {detail.subjectUserId} ↗</Button>
            : !subject && <span>{detail.subjectUserId || "全群"}</span>}
        </Space>
        <Paragraph copyable={!readOnly}>{detail.content}</Paragraph>
        <div>置信度 {Math.round(detail.confidence * 100)}% · 更新于 {formatTime(detail.updatedAt)}</div>
        {!readOnly && <>
          <div>{memorySourceLabel(detail.sourceKind)} · 召回 {detail.accessCount ?? 0} 次 · 证据 {detail.provenance.evidenceCount} 条</div>
          <div>权重 {Math.round(detail.salience * 100)}% · {visibilityLabels[detail.visibility] ?? detail.visibility} · {detail.expiresAt ? `至 ${formatTime(detail.expiresAt)}` : "永久有效"}</div>
          <div>首次观察 {formatTime(detail.provenance.firstObservedAt)}<br />最近确认 {formatTime(detail.provenance.lastConfirmedAt)}</div>
          {detail.lastAccessedAt && <div>最后召回 {formatTime(detail.lastAccessedAt)}</div>}
          {!!detail.evidenceMessageIds.length && <Text type="secondary" copyable={{ text: detail.evidenceMessageIds.join(",") }}>
            证据消息 {detail.evidenceMessageIds.join(", ")}
          </Text>}
          <Popconfirm title="删除这一条记忆？" onConfirm={() => remove(detail.id)}>
            <Button danger disabled={disabled}>删除记忆</Button>
          </Popconfirm>
        </>}
      </div>}
    </AgentSheet>
    {!readOnly && <><MemoryEditDrawer memory={editing} saving={saving} onClose={() => setEditing(null)} onSave={saveEdit} />
    <Drawer open={creating} size="min(520px, 100vw)" rootClassName="agent-sheet" title="新增记忆" onClose={() => setCreating(false)}>
      <Form form={createForm} layout="vertical" onFinish={saveCreate} initialValues={{ type: "manual", salience: 0.7, confidence: 0.9 }}>
        <Form.Item name="type" label="类型" rules={[{ required: true }]}><Select options={memoryTypes} /></Form.Item>
        <Form.Item name="key" label="Key（同类型下唯一）" rules={[{ required: true, message: "请输入 key" }]}><Input maxLength={128} placeholder="如 群规 / display_name" /></Form.Item>
        <Form.Item name="content" label="内容" rules={[{ required: true, message: "请输入内容" }]}><Input.TextArea autoSize={{ minRows: 4, maxRows: 10 }} maxLength={2000} showCount /></Form.Item>
        <Form.Item name="subjectUserId" label={telegram ? "归属 Telegram 成员" : "归属 QQ 成员"}>
          <MemberPicker key={groupId} groupId={groupId} placeholder="搜索本群成员，留空为群级" nameOf={(id) => id} rosterOnly={platform !== "qq"} />
        </Form.Item>
        <Row gutter={16}>
          <Col span={12}><Form.Item name="salience" label="显著度"><InputNumber min={0} max={1} step={0.05} style={{ width: "100%" }} /></Form.Item></Col>
          <Col span={12}><Form.Item name="confidence" label="置信度"><InputNumber min={0} max={1} step={0.05} style={{ width: "100%" }} /></Form.Item></Col>
        </Row>
        <Form.Item name="expiresInDays" label="有效期（天）"><InputNumber min={1} max={3650} placeholder="留空则永久有效" style={{ width: "100%" }} /></Form.Item>
        <Space><Button type="primary" htmlType="submit" loading={saving}>新增</Button><Button onClick={() => setCreating(false)}>取消</Button></Space>
      </Form>
    </Drawer></>}
  </>;
}
