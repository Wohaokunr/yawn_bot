// 关系边详情与成员关系档案两个抽屉；所有视图点击边/成员都汇到这里，行为一致。
import {
  AimOutlined, DeleteOutlined, EditOutlined, FilterOutlined, PlusOutlined, RetweetOutlined,
} from "@ant-design/icons";
import { Button, Descriptions, Empty, Popconfirm, Segmented, Space, Spin, Tag, Tooltip, Typography } from "antd";
import { useMemo, useState } from "react";
import { AgentSheet, AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { PagedRows } from "../agent-workspace/PagedRows";
import { RELATION_SOURCE_META } from "../agent-meta";
import { relationTypeColor, relationTypeLabel } from "../relation-meta";
import { formatTime, QueryErrorAlert } from "../shared";
import type { AgentRelationItem, AgentRelationListItem } from "../types";
import { MemberPerspective } from "./MemberPerspective";
import { Meter } from "./RelationCharts";
import { roleTag } from "./MemberPicker";
import { memberProfiles } from "./analysis/profiles";
import {
  canReverse, CONFIDENCE_TIER_LABEL, confidenceTier, directionMark, freshnessTier, FRESHNESS_LABEL,
  MENTION, mutualMentionIds, relationSentence, relativeTime,
} from "./analysis/records";
import type { RelationsContext } from "./relations-context";

const { Text, Paragraph } = Typography;

export function ConfidencePill({ value }: { value: number }): React.JSX.Element {
  const tier = confidenceTier(value);
  return (
    <Tooltip title={`置信度 ${value.toFixed(2)} · ${CONFIDENCE_TIER_LABEL[tier]}`}>
      <span className={`rel-conf is-${tier}`}>
        <span className="rel-conf-track"><span className="rel-conf-fill" style={{ width: `${Math.round(value * 100)}%` }} /></span>
        <span className="rel-conf-num">{Math.round(value * 100)}%</span>
      </span>
    </Tooltip>
  );
}

export function FreshnessText({ iso }: { iso: string | null }): React.JSX.Element {
  const tier = freshnessTier(iso);
  return (
    <Tooltip title={iso ? `${formatTime(iso)} · ${FRESHNESS_LABEL[tier]}` : "没有记录时间"}>
      <span className={`rel-fresh is-${tier}`}><span className="rel-fresh-dot" aria-hidden="true" />{relativeTime(iso)}</span>
    </Tooltip>
  );
}

export function MemberChip({ userId, name, onClick }: { userId: string; name: string; onClick?: () => void }): React.JSX.Element {
  const content = <>
    <span className="rel-avatar is-xs" aria-hidden="true" data-initial={name.slice(0, 1)} />
    <span className="rel-member-chip-name">{name}</span>
  </>;
  return onClick
    ? <button type="button" className="rel-member-chip" onClick={onClick} title={`${name}（${userId}）`}>{content}</button>
    : <span className="rel-member-chip" title={`${name}（${userId}）`}>{content}</span>;
}

export function EdgeDetailDrawer({
  ctx,
  edge,
  onClose,
}: {
  ctx: RelationsContext;
  edge: AgentRelationListItem | null;
  onClose: () => void;
}): React.JSX.Element {
  const graphEdges = ctx.graph.data?.edges;
  // 同一对成员之间的其它关系边（任意方向），用于判断是否互相、是否存在冲突。
  const siblings = useMemo(() => {
    if (!edge || !graphEdges) return null;
    return graphEdges.filter((item) => item.id !== edge.id
      && ((item.subjectUserId === edge.subjectUserId && item.objectUserId === edge.objectUserId)
        || (item.subjectUserId === edge.objectUserId && item.objectUserId === edge.subjectUserId)));
  }, [edge, graphEdges]);
  const reverse = edge?.mutual ?? !!edge?.reverseId;
  const subjectName = edge ? ctx.nameOf(edge.subjectUserId) : "";
  const objectName = edge ? ctx.nameOf(edge.objectUserId) : "";
  const writable = !ctx.readOnly && !ctx.locked;

  return (
    <AgentSheet open={!!edge} width={460} title="关系详情" onClose={onClose} className="rel-edge-drawer">
      {edge && (
        <div className="rel-drawer-stack">
          <div className="rel-edge-hero">
            <MemberChip userId={edge.subjectUserId} name={subjectName} onClick={() => ctx.openMember(edge.subjectUserId)} />
            <div className="rel-edge-hero-link" style={{ "--rel-type-color": relationTypeColor(edge.type) } as React.CSSProperties}>
              <span className="rel-edge-hero-type">{relationTypeLabel(edge.type)}</span>
              <span className="rel-edge-hero-line" aria-hidden="true">{directionMark(edge.type, reverse)}</span>
            </div>
            <MemberChip userId={edge.objectUserId} name={objectName} onClick={() => ctx.openMember(edge.objectUserId)} />
          </div>
          <Paragraph className="rel-sentence">{relationSentence(subjectName, edge.type, objectName)}。</Paragraph>
          <Descriptions column={1} size="small" bordered className="rel-desc">
            <Descriptions.Item label="置信度"><ConfidencePill value={edge.confidence} /></Descriptions.Item>
            <Descriptions.Item label="最后见到"><FreshnessText iso={edge.lastSeenAt} /></Descriptions.Item>
            {!ctx.readOnly && edge.sourceKind && <Descriptions.Item label="来源"><Tag color={RELATION_SOURCE_META[edge.sourceKind]?.color}>{RELATION_SOURCE_META[edge.sourceKind]?.label ?? edge.sourceKind}</Tag></Descriptions.Item>}
            {!ctx.readOnly && <Descriptions.Item label="证据数">{edge.evidenceCount} 次</Descriptions.Item>}
            <Descriptions.Item label="备注">{edge.note || <Text type="secondary">无备注</Text>}</Descriptions.Item>
            <Descriptions.Item label="成员编号"><Text copyable className="rel-mono">{edge.subjectUserId}</Text> {directionMark(edge.type, reverse)} <Text copyable className="rel-mono">{edge.objectUserId}</Text></Descriptions.Item>
          </Descriptions>
          {siblings && siblings.length > 0 && (
            <section>
              <div className="rel-section-title">这两人之间的其它关系</div>
              <PagedRows key={edge.id} rows={siblings} phoneSize={3}>{(page) => <div className="rel-mini-list">
                {page.map((item) => (
                  <button key={item.id} type="button" className="rel-mini-row" onClick={() => ctx.openEdge(item)}>
                    <Tag color={relationTypeColor(item.type)}>{relationTypeLabel(item.type)}</Tag>
                    <Text>{ctx.nameOf(item.subjectUserId)} {directionMark(item.type)} {ctx.nameOf(item.objectUserId)}</Text>
                    <span className="rel-grow" />
                    <ConfidencePill value={item.confidence} />
                  </button>
                ))}
              </div>}</PagedRows>
            </section>
          )}
          <Space wrap>
            <Button icon={<AimOutlined />} onClick={() => ctx.focusInGraph(edge.subjectUserId)}>定位</Button>
            {writable && <Button icon={<EditOutlined />} type="primary" onClick={() => ctx.openEdit(edge)}>编辑</Button>}
            {writable && canReverse(edge.type) && !reverse && (
              <Tooltip title={`新建 ${objectName} → ${subjectName} 的同类型关系`}>
                <Button icon={<RetweetOutlined />} onClick={() => { void ctx.createReverse([edge]); }}>新增反向</Button>
              </Tooltip>
            )}
            {writable && (
              <Popconfirm title="删除这条关系？" okButtonProps={{ danger: true }} onConfirm={async () => { if (await ctx.removeEdges([edge.id])) onClose(); }}>
                <Button danger icon={<DeleteOutlined />}>删除</Button>
              </Popconfirm>
            )}
          </Space>
        </div>
      )}
    </AgentSheet>
  );
}

type MemberEdgeFilter = "all" | "out" | "in";

export function MemberDrawer({
  ctx,
  userId,
  onClose,
}: {
  ctx: RelationsContext;
  userId: string | null;
  onClose: () => void;
}): React.JSX.Element {
  const graph = ctx.graph.data;
  const phone = useAgentPhone();
  const [view, setView] = useState("overview");
  const [direction, setDirection] = useState<MemberEdgeFilter>("all");
  const profile = useMemo(() => {
    if (!userId || !graph) return null;
    return memberProfiles(graph).find((item) => item.userId === userId) ?? null;
  }, [graph, userId]);
  const mutual = useMemo(() => (graph ? mutualMentionIds(graph.edges) : new Set<string>()), [graph]);
  const edges = useMemo(() => {
    if (!userId || !graph) return [];
    return graph.edges
      .filter((edge) => {
        if (direction === "all") return edge.subjectUserId === userId || edge.objectUserId === userId;
        return edge.type === MENTION && (direction === "out" ? edge.subjectUserId : edge.objectUserId) === userId;
      })
      .sort((a, b) => b.confidence - a.confidence);
  }, [graph, userId, direction]);
  // 按类型分组展示，组内按置信度降序。
  const grouped = useMemo(() => {
    const map = new Map<string, AgentRelationItem[]>();
    for (const edge of edges) {
      const bucket = map.get(edge.type);
      if (bucket) bucket.push(edge);
      else map.set(edge.type, [edge]);
    }
    const ordered = [...map.values()].sort((a, b) => b.length - a.length).flat();
    return { ordered, map };
  }, [edges]);
  const name = userId ? ctx.nameOf(userId) : "";
  const hasPerspective = !ctx.readOnly || graph?.agents?.some((agent) => agent.contacts.some((person) => person.userId === userId));
  const panes = [["overview", "概览"], ...(hasPerspective ? [["portrait", "印象"]] : []), ...(profile?.total ? [["edges", "关系"]] : [])];
  const current = panes.some(([key]) => key === view) ? view : "overview";
  const show = (key: string) => !phone || current === key;

  return (
    <AgentSheet open={!!userId} width={480} title={userId ? `${name} · 关系档案` : ""} onClose={onClose} className="rel-member-drawer">
      {userId && ctx.graph.error && <QueryErrorAlert error={ctx.graph.error} onRetry={ctx.graph.reload} />}
      {userId && !graph && !ctx.graph.error && <div className="rel-center"><Spin /></div>}
      {userId && graph && !ctx.graph.error && (
        <div className="rel-drawer-stack">
          {phone && panes.length > 1 && <AgentViews value={current} onChange={setView} label="关系档案" views={panes} />}
          {show("overview") && <div className="rel-member-hero">
            <span className="rel-avatar is-lg" aria-hidden="true" data-initial={name.slice(0, 1)} />
            <div className="rel-member-hero-text">
              <Space size={6} wrap><Text strong className="rel-member-hero-name">{name}</Text>{roleTag(profile?.role)}</Space>
              <Text type="secondary" copyable className="rel-mono">{userId}</Text>
            </div>
          </div>}
          {show("portrait") && <MemberPerspective key={userId} ctx={ctx} userId={userId} />}
          {show("overview") && <Space wrap>
            {(profile?.total || graph.agents?.some((agent) => agent.contacts.some((person) => person.userId === userId))) ? (
              <Button size="small" icon={<AimOutlined />} onClick={() => ctx.focusInGraph(userId)}>图谱中聚焦</Button>
            ) : null}
            {!!profile?.total && <Button size="small" icon={<FilterOutlined />} onClick={() => { ctx.patchFilters({ member: userId }, "table"); onClose(); }}>列表只看 TA</Button>}
            {!ctx.readOnly && <Button size="small" icon={<PlusOutlined />} disabled={ctx.locked} onClick={() => ctx.openCreate({ subjectUserId: userId })}>新增与 TA 的关系</Button>}
          </Space>}
          {profile && profile.total > 0 ? (
            <>
              {show("overview") && <>
                <div className="rel-stat-grid">
                  <div><span>记录条数</span><strong>{profile.total}</strong></div>
                  <div><span>关联人数</span><strong>{profile.neighbors}</strong></div>
                  <div><span>提及 / 被提及人数</span><strong>{profile.outgoing} / {profile.incoming}</strong></div>
                  <div><span>双向提及人数</span><strong>{profile.mutual}</strong></div>
                </div>
                <div>
                  <div className="rel-section-title">平均置信度 {Math.round(profile.avgConfidence * 100)}%</div>
                  <Meter value={profile.avgConfidence} label="平均置信度" />
                </div>
                {profile.highestConfidence && (
                  <Text type="secondary" className="rel-small">
                    最高置信记录 · {ctx.nameOf(profile.highestConfidence.otherId)}（{relationTypeLabel(profile.highestConfidence.edge.type)} · {Math.round(profile.highestConfidence.edge.confidence * 100)}%）· 最近一次 {relativeTime(profile.lastSeenAt)}
                  </Text>
                )}
              </>}
              {show("edges") && <>
                <div className="rel-member-edges-head">
                  {!phone && <div className="rel-section-title">关系明细</div>}
                  <Segmented
                    size="small"
                    value={direction}
                    onChange={(value) => setDirection(value as MemberEdgeFilter)}
                    options={[
                      { value: "all", label: `全部 ${profile.total}` },
                      { value: "out", label: `提及 ${profile.outgoing} 人` },
                      { value: "in", label: `被提及 ${profile.incoming} 人` },
                    ]}
                  />
                </div>
                {grouped.ordered.length === 0 ? <Empty description="这个方向暂无关系" /> :
                  <PagedRows key={userId + direction} rows={grouped.ordered} phoneSize={4}>{(page) =>
                    [...new Set(page.map((edge) => edge.type))].map((type) => (
                      <section key={type} className="rel-member-type-group">
                        <div className="rel-member-type-head">
                          <span className="rel-type-dot" style={{ background: relationTypeColor(type) }} />
                          <Text strong>{relationTypeLabel(type)}</Text>
                          <Text type="secondary">{grouped.map.get(type)?.length}</Text>
                        </div>
                        <div className="rel-mini-list">
                          {page.filter((edge) => edge.type === type).map((edge) => {
                            const outgoing = edge.subjectUserId === userId;
                            const otherId = outgoing ? edge.objectUserId : edge.subjectUserId;
                            return (
                              <button key={edge.id} type="button" className="rel-mini-row" onClick={() => ctx.openEdge(edge)}>
                                <span className="rel-dir">{directionMark(edge.type, mutual.has(edge.id), outgoing)}</span>
                                <span className="rel-avatar is-xs" aria-hidden="true" data-initial={ctx.nameOf(otherId).slice(0, 1)} />
                                <Text ellipsis className="rel-mini-name">{ctx.nameOf(otherId)}</Text>
                                {edge.note && <Text type="secondary" ellipsis className="rel-mini-note">{edge.note}</Text>}
                                <span className="rel-grow" />
                                <ConfidencePill value={edge.confidence} />
                              </button>
                            );
                          })}
                        </div>
                      </section>
                    ))}</PagedRows>}
              </>}
            </>
          ) : (
            show("overview") && <Empty description="暂无与其他群友的关系记录" />
          )}
        </div>
      )}
    </AgentSheet>
  );
}
