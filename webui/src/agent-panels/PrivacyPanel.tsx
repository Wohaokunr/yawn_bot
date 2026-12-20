import { useState } from "react";
import { App as AntApp, Button, Empty, Input, Pagination, Popconfirm, Skeleton, Tag } from "antd";
import { useAgentPage } from "../agent-workspace/PagedRows";
import { api } from "../api";
import { isEntityId } from "../entity-id";
import { formatTime, QueryErrorAlert, useApiQuery } from "../shared";
import type { PrivacyItem } from "../types";
import "./memories.css";

export function PrivacyPanel({ groupId }: { groupId: string }): React.JSX.Element {
  const { message } = AntApp.useApp();
  const { phone, page, pageSize, setPage } = useAgentPage();
  const [userId, setUserId] = useState("");
  const [saving, setSaving] = useState("");
  const query = useApiQuery({
    queryKey: ["agent-privacy", groupId, page, pageSize, userId],
    keepPreviousData: false,
    fetcher: (signal) => api<PrivacyItem[]>(
      `/agent/groups/${groupId}/privacy?page=${page}&pageSize=${pageSize}` + (userId ? "&userId=" + userId : ""), { signal },
    ),
    invalidation: { resources: ["agent_member_data", "agent_group_data"], scope: { groupId } },
  });
  const toggle = async (row: PrivacyItem) => {
    if (query.stale || saving) return;
    setSaving(row.userId);
    try {
      await api(`/agent/groups/${groupId}/privacy/${row.userId}`, {
        method: "PATCH", body: JSON.stringify({ optedOut: !row.optedOut }),
      });
      message.success(row.optedOut ? "新消息可参与记忆，已删除的数据不会恢复" : "已退出记忆并清理该成员的相关数据");
      query.reload();
    } catch (error) {
      message.error((error as Error).message);
    } finally { setSaving(""); }
  };
  const total = query.data?.meta.total;
  return <section className="memory-archive">
    <header>
      <h3>成员记忆授权 <span>{total ?? "—"}</span></h3>
      <Input.Search placeholder="按成员编号查找" allowClear aria-label="查找隐私成员" onSearch={(input) => {
        const value = input.trim();
        if (value && !isEntityId(value)) { message.warning("请输入用户档案中的成员编号"); return; }
        setUserId(value);
        setPage(1);
      }} />
    </header>
    <small>仅列出调整过授权的成员。退出后，后续消息不再进入 Agent 上下文。</small>
    {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : !query.data ? <Skeleton active /> : query.data.data.length ? <div className="memory-grid">
        {query.data.data.map((row) => <article key={row.userId}>
          <header><strong>{row.userId}</strong>
            <Tag color={row.optedOut ? "orange" : "green"}>{row.optedOut ? "已退出记忆" : "允许记录"}</Tag>
          </header>
          <footer>
            <Popconfirm title={row.optedOut ? "重新允许记录这位成员的新消息？" : "让该成员退出本群记忆？"}
              description={row.optedOut ? "已删除的数据不会恢复。" : "将清除这位成员相关的记忆、关系与消息，操作无法撤销。"}
              onConfirm={() => toggle(row)}>
              <Button type="link" danger={!row.optedOut} loading={saving === row.userId} disabled={query.stale || !!saving}>
                {row.optedOut ? "恢复后续记录" : "退出记忆"}
              </Button>
            </Popconfirm>
            <time>{formatTime(row.updatedAt)}</time>
          </footer>
        </article>)}
      </div> : <Empty description="暂无成员隐私记录" />}
    <Pagination current={page} pageSize={pageSize} simple={phone} total={total} hideOnSinglePage showSizeChanger={false} onChange={setPage} />
  </section>;
}
