import { DeleteOutlined } from "@ant-design/icons";
import { Button, Checkbox, Empty, Popconfirm, Segmented, Tag, Typography } from "antd";
import { useMemo, useState } from "react";
import { PagedRows } from "../../agent-workspace/PagedRows";
import { relationTypeColor, relationTypeLabel } from "../../relation-meta";
import type { AgentRelationItem } from "../../types";
import { reviewQueues } from "../analysis/review";
import { InsightPanel } from "../RelationCharts";
import { ConfidencePill, FreshnessText } from "../RelationDetailDrawers";
import type { RelationsContext } from "../relations-context";

const { Text } = Typography;
const BATCH_LIMIT = 200;
const hints = {
  review: "低置信或至少 60 天未见的记录。两项都命中只列一次。",
  low: "置信度低于 40%。请结合备注和来源判断是否需要更正。",
  stale: "至少 60 天未见新记录。未观察到后续互动不能证明关系已改变。",
  conflicts: "同一对成员有不同性质的记录，可能来自不同时间或情境。按成员对列出。",
};

export function ReviewQueue({ ctx, edges }: { ctx: RelationsContext; edges: AgentRelationItem[] }) {
  const [queue, setQueue] = useState<keyof typeof hints>("review");
  const [checked, setChecked] = useState<string[]>([]);
  const queues = useMemo(() => reviewQueues(edges), [edges]);
  const rows = queue === "conflicts" ? queues.conflicts.flatMap((item) => item.edges) : queues[queue];
  const ids = new Set(rows.map((edge) => edge.id));
  const selected = checked.filter((id) => ids.has(id));
  const limit = Math.min(rows.length, BATCH_LIMIT);

  const renderEdgeRow = (edge: AgentRelationItem) => (
    <div key={edge.id} className="rel-queue-row">
      {!ctx.readOnly && (
        <Checkbox
          checked={selected.includes(edge.id)}
          disabled={ctx.locked || (selected.length >= limit && !selected.includes(edge.id))}
          onChange={(event) => setChecked(event.target.checked ? [...selected, edge.id] : selected.filter((id) => id !== edge.id))}
          aria-label="选择这条关系"
        />
      )}
      <button type="button" className="rel-queue-main" onClick={() => ctx.openEdge(edge)}>
        <span className="rel-ellipsis">{ctx.nameOf(edge.subjectUserId)}</span>
        <Tag color={relationTypeColor(edge.type)} className="rel-cell-type">{relationTypeLabel(edge.type)}</Tag>
        <span className="rel-ellipsis">{ctx.nameOf(edge.objectUserId)}</span>
      </button>
      <ConfidencePill value={edge.confidence} />
      <FreshnessText iso={edge.lastSeenAt} />
    </div>
  );

  return (
    <InsightPanel title="待复核" className="rel-queue-panel" extra={
      <Segmented
        size="small" value={queue}
        onChange={(value) => { setQueue(value as keyof typeof hints); setChecked([]); }}
        options={[
          { value: "review", label: `待查 ${queues.review.length}` },
          { value: "low", label: `低置信 ${queues.low.length}` },
          { value: "stale", label: `长期未见 ${queues.stale.length}` },
          { value: "conflicts", label: `标签冲突 ${queues.conflicts.length} 对` },
        ]}
      />
    }>
      <Text type="secondary" className="rel-small rel-queue-hint">{hints[queue]}</Text>
      {!rows.length ? <Empty description="这一类没有需要处理的关系" /> : <>
        {!ctx.readOnly && <div className="rel-queue-actions">
          <Checkbox
            checked={selected.length === limit}
            indeterminate={selected.length > 0 && selected.length < limit}
            disabled={ctx.locked}
            onChange={(event) => setChecked(event.target.checked ? rows.slice(0, limit).map((edge) => edge.id) : [])}
          >{rows.length > limit ? `选前 ${limit} 条` : `全选 ${limit} 条`}</Checkbox>
          <Popconfirm title={`删除选中的 ${selected.length} 条关系？`} okButtonProps={{ danger: true }} disabled={!selected.length || ctx.locked}
            onConfirm={async () => { if (await ctx.removeEdges(selected)) setChecked([]); }}>
            <Button size="small" danger icon={<DeleteOutlined />} disabled={ctx.locked || !selected.length}>删除（{selected.length}）</Button>
          </Popconfirm>
        </div>}
        <div className="rel-queue-list">
          {queue === "conflicts"
            ? <PagedRows rows={queues.conflicts} phoneSize={2}>{(items) => items.map((conflict) => (
              <div key={conflict.key} className="rel-conflict">
                <Text strong className="rel-small">{ctx.nameOf(conflict.a)} — {ctx.nameOf(conflict.b)} · {conflict.reason}</Text>
                {conflict.edges.map(renderEdgeRow)}
              </div>
            ))}</PagedRows>
            : <PagedRows key={queue} rows={rows} phoneSize={4}>{(items) => items.map(renderEdgeRow)}</PagedRows>}
        </div>
      </>}
    </InsightPanel>
  );
}
