import { SearchOutlined } from "@ant-design/icons";
import { Button, Empty, Input, Pagination, Select, Skeleton, Space, Tag, Typography } from "antd";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { hourLabel } from "../activity-chart";
import { AgentSheet } from "../agent-workspace/AgentSheet";
import { useAgentPage } from "../agent-workspace/PagedRows";
import { api } from "../api";
import { MEMORY_ROLE_OPTIONS } from "../agent-meta";
import { useDebouncedValue } from "../directory/components";
import { formatTime, QueryErrorAlert, useApiQuery } from "../shared";
import type { AgentMessageItem } from "../types";
import { platformName, scopeLink } from "../workspace";
import "./memories.css";

export function AgentMessagesPanel({ groupId }: { groupId: string }): React.JSX.Element {
  const [params, setParams] = useSearchParams();
  const hour = params.get("messages.hour");
  const { phone, page, pageSize, setPage } = useAgentPage();
  const [selected, setSelected] = useState("");
  const [search, setSearch] = useState("");
  const term = useDebouncedValue(search.trim());
  const [role, setRole] = useState("");
  const query = useApiQuery({
    queryKey: ["agent-messages", groupId, hour, page, pageSize, term, role],
    fetcher: (signal) => api<AgentMessageItem[]>(
      `/agent/groups/${groupId}/messages?page=${page}&pageSize=${pageSize}&search=${encodeURIComponent(term)}&role=${role}` +
        (hour ? "&hour=" + encodeURIComponent(hour) : ""),
      { signal },
    ).then((r) => ({ rows: r.data, total: r.meta.total ?? 0, platform: r.meta.platform })),
    invalidation: {
      resources: ["agent_member_data", "agent_group_data"],
      scope: { groupId },
    },
  });

  const openDebugger = (messageId: string): void => {
    const next = new URLSearchParams(params);
    next.set("tab", "debug");
    next.set("debug.messageId", messageId);
    setParams(next);
  };
  const platform = query.data?.platform;
  const picked = query.data?.rows.find((row) => row.id === selected);
  const detail = (row: AgentMessageItem) => <>
    <header>
      <Space wrap size={6}>
        <strong>{row.senderName || row.userId}</strong>
        <Tag>{MEMORY_ROLE_OPTIONS.find((item) => item.value === row.role)?.label || row.role}</Tag>
      </Space>
      <time>{formatTime(row.receivedAt)}</time>
    </header>
    <Typography.Paragraph copyable>{row.text}</Typography.Paragraph>
    {row.role !== "bot" && <Space wrap>
      <Link to={scopeLink(`/users?user=${row.userId}`, platform || "")}>成员 {row.userId} ↗</Link>
      {platform === "qq" && <Button aria-label="调试" disabled={query.stale} onClick={() => { setSelected(""); openDebugger(row.messageId); }}>调试</Button>}
    </Space>}
  </>;
  return <section className="memory-archive">
    <header>
      <h3>短期消息 <span>{query.data?.total ?? "—"}</span></h3>
      {platform && <Tag>{platformName(platform)}</Tag>}
    </header>
    <small>仅展示保留期内的消息。已退出记忆的成员不会出现在这里。</small>
    {hour && <div className="message-hour">
      <time>北京时间 · {hourLabel(hour)} 起 1 小时</time>
      <Button type="link" size="small" onClick={() => {
        const next = new URLSearchParams(params);
        next.delete("messages.hour");
        setParams(next);
      }}>全部时段</Button>
    </div>}
    <div className="memory-filters">
      <Input prefix={<SearchOutlined />} placeholder={phone ? "消息或昵称" : "搜索消息或昵称"} aria-label="搜索消息" allowClear value={search}
        maxLength={120} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
      <Select aria-label="消息角色" value={role} onChange={(value) => { setRole(value); setPage(1); }} options={MEMORY_ROLE_OPTIONS} />
    </div>
    {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : !query.data ? <Skeleton active /> : !query.data.rows.length ? <Empty description="没有符合条件的消息" />
      : phone ? <div className="memory-grid" aria-busy={query.stale}>
        {query.data.rows.map((row) => <button key={row.id} type="button" disabled={query.stale} onClick={() => setSelected(row.id)}>
          <strong className="message-name">{row.senderName || row.userId}
            <time>{formatTime(row.receivedAt).slice(5, 16)}</time>
          </strong>
          <span className="memory-brief">{row.text}</span>
        </button>)}
      </div> : <div className="message-transcript" aria-busy={query.stale}>
        {query.data.rows.map((row) => <article key={row.id} data-bot={row.role === "bot"}>{detail(row)}</article>)}
      </div>}
    {phone && <AgentSheet title="消息详情" open={!!picked} onClose={() => setSelected("")}>
      {picked && <div className="message-transcript"><article>{detail(picked)}</article></div>}
    </AgentSheet>}
    <Pagination current={page} pageSize={pageSize} simple={phone} total={query.data?.total} hideOnSinglePage showSizeChanger={false} onChange={setPage} />
  </section>;
}
