import {
  Alert, App as AntApp, Button, Card, Col, Drawer, Form, Input, InputNumber,
  Empty, Pagination, Popconfirm, Row, Select, Skeleton, Space, Statistic, Tag, Typography,
} from "antd";
import { SearchOutlined } from "@ant-design/icons";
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

const memoryTypes = Object.entries(MEMORY_TYPE_META).map(([value, { label }]) => ({ value, label }));

export function MemoriesPanel({ groupId, readOnly = false, subject }: {
  groupId: string;
  readOnly?: boolean;
  subject?: string;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [searchParams, setSearchParams] = useSearchParams();
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [type, setType] = useState("");
  const term = useDebouncedValue(search.trim());
  const manageGroup = !readOnly && !subject;
  const [editing, setEditing] = useState<MemoryItem | null>(null);
  const [creating, setCreating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [createForm] = Form.useForm();

  const query = useApiQuery({
    queryKey: ["agent-memories", groupId, subject, page, term, type, readOnly],
    keepPreviousData: false,
    fetcher: (signal) => api<MemoryItem[]>(
      `/agent/groups/${groupId}/memories?page=${page}&pageSize=20&search=${encodeURIComponent(term)}`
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
    next.set("tab", "profiles");
    next.set("profiles.userId", userId);
    setSearchParams(next, { replace: true });
  };
  const remove = async (id: string) => {
    if (readOnly || query.stale) return;
    try {
      await api(`/agent/groups/${groupId}/memories/${id}`, { method: "DELETE" });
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
  const disabled = query.stale || !query.data || !!query.error;

  return <>
    {manageGroup && <>
      <Row gutter={[12, 12]} className="section-row">
        <Col xs={12} md={6}><Card size="small"><Statistic title="有效记忆" value={status?.total ?? "—"} suffix="条" /></Card></Col>
        <Col xs={12} md={6}><Card size="small"><Statistic title="待整理消息" value={status?.pendingMessages ?? "—"} suffix="条" /></Card></Col>
        <Col xs={24} md={12}><Card size="small"><div className="ag-stat-line">
          <Space wrap size={[8, 8]}>{Object.entries(status?.countsByType ?? {}).map(([type, count]) => <Tag key={type} color={MEMORY_TYPE_META[type]?.color}>{memoryTypeLabel(type)} × {count}</Tag>)}</Space>
          <Text type="secondary">最后成功：{status?.lastSuccessAt ? formatTime(status.lastSuccessAt) : "尚未整理"}</Text>
          {status?.accessTotal !== undefined && <Text type="secondary">累计召回 {status.accessTotal} 次 · 被用到过 {status.accessedMemories ?? 0} 条 · 周摘要 {status.weeklySummaries ?? 0} 条 · 7 天内到期 {status.expiringWithin7Days ?? 0} 条</Text>}
        </div></Card></Col>
      </Row>
      {status && !status.runtimeEnabled && <Alert type="info" showIcon message="Agent 总开关已关闭，自动记忆已暂停" description="新群消息不会进入 Agent 记忆采集，定时整理也不会运行；已有记忆仍可查看、导出或手工维护。" className="section-alert" />}
      {status?.lastError && <Alert type="error" showIcon closable message={`最近整理失败（连续 ${status.consecutiveFailures} 次）`} description={status.lastError} className="section-alert" />}
      {status?.rebuildRequired && <Alert type="warning" showIcon message="派生记忆正在重建" description="系统会按连续批次处理保留期内原始消息；手工记忆不会被覆盖。" className="section-alert" />}
    </>}
    <section className="memory-archive">
      <header>
        <h3>{subject ? "成员记忆" : readOnly ? "公开记忆" : "群记忆"} <span>{total ?? "—"}</span> {platformTag}</h3>
        {manageGroup && <>
          <Button type="primary" disabled={disabled} onClick={() => { setCreating(true); createForm.resetFields(); }}>新增记忆</Button>
          <Button disabled={disabled} onClick={exportData}>导出 JSON</Button>
        </>}
      </header>
      {manageGroup && <details className="memory-maintenance">
        <summary>整理与清理</summary>
        <Space wrap>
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
      </details>}
      <div className="memory-filters">
        <Input prefix={<SearchOutlined />} placeholder="搜索标题或内容" allowClear maxLength={120} aria-label="搜索记忆"
          value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
        <Select aria-label="记忆类型" value={type} options={[{ value: "", label: "全部类型" }, ...memoryTypes.filter(({ value }) => !subject || value !== "summary")]}
          onChange={(value) => { setType(value); setPage(1); }} />
      </div>
      {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
        : !query.data ? <Skeleton active />
        : rows.length ? <div className="memory-grid">
          {rows.map((row) => <article key={row.id}>
            <header>
              <Tag color={MEMORY_TYPE_META[row.type]?.color}>{memoryTypeLabel(row.type)}</Tag>
              <strong title={row.key}>{profileKeyLabel(row.key)}</strong>
            </header>
            <Paragraph copyable={!readOnly}>{row.content}</Paragraph>
            <footer>
              {row.subjectUserId && !subject
                ? <Button type="link" size="small" onClick={() => openProfile(row.subjectUserId!)}>成员 {row.subjectUserId} ↗</Button>
                : !subject && <span>全群</span>}
              <span>置信度 {Math.round(row.confidence * 100)}%</span>
              <time>{formatTime(row.updatedAt)}</time>
            </footer>
            {!readOnly && <>
              <details>
                <summary>{memorySourceLabel(row.sourceKind)} · 召回 {row.accessCount ?? 0} 次 · 证据 {row.provenance.evidenceCount} 条</summary>
                <div>权重 {Math.round(row.salience * 100)}% · {row.visibility} · {row.expiresAt ? `至 ${formatTime(row.expiresAt)}` : "永久有效"}</div>
                <div>首次观察 {formatTime(row.provenance.firstObservedAt)} · 最近确认 {formatTime(row.provenance.lastConfirmedAt)}</div>
                {row.lastAccessedAt && <div>最后召回 {formatTime(row.lastAccessedAt)}</div>}
                {row.evidenceMessageIds.length > 0 && <Text type="secondary" copyable={{ text: row.evidenceMessageIds.join(",") }}>证据消息 {row.evidenceMessageIds.join(", ")}</Text>}
              </details>
              <Space wrap>
                <Button size="small" disabled={disabled} onClick={() => openEdit(row)}>编辑</Button>
                <Popconfirm title="删除这一条记忆？" onConfirm={() => remove(row.id)}>
                  <Button size="small" danger disabled={disabled}>删除</Button>
                </Popconfirm>
              </Space>
            </>}
          </article>)}
        </div> : <Empty description={term || type ? "没有符合筛选条件的记忆" : "暂无记忆"} />}
      <Pagination current={page} pageSize={20} total={total} hideOnSinglePage showSizeChanger={false} onChange={setPage} />
      {subject && !readOnly && <Popconfirm title={`清理成员 ${subject} 的全部 Agent 数据？`} onConfirm={() => removeMember(subject)}>
        <DangerActionButton disabled={disabled || !total}>清理该成员的 Agent 数据</DangerActionButton>
      </Popconfirm>}
    </section>
    {!readOnly && <><MemoryEditDrawer memory={editing} saving={saving} onClose={() => setEditing(null)} onSave={saveEdit} />
    <Drawer open={creating} width={520} title="新增记忆" onClose={() => setCreating(false)}>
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
