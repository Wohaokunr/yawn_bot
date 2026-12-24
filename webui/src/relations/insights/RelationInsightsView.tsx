import { Button, Empty, Typography } from "antd";
import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { AgentViews, useAgentPhone } from "../../agent-workspace/AgentSheet";
import { PagedRows } from "../../agent-workspace/PagedRows";
import type { AgentRelationGraph } from "../../types";
import {
  betweenness, BRIDGE_NODE_LIMIT, communityColor, communityGroups, detectCommunities, memberNetwork, networkStats,
} from "../analysis/network";
import { memberProfiles } from "../analysis/profiles";
import { MENTION, mutualMentionIds } from "../analysis/records";
import { InsightPanel } from "../RelationCharts";
import type { RelationsContext } from "../relations-context";
import { Distributions } from "./Distributions";
import { GroupPerspective } from "./GroupPerspective";
import { ReviewQueue } from "./ReviewQueue";

const { Text } = Typography;
type Props = { ctx: RelationsContext; graph: AgentRelationGraph };

function PersonList({ ctx, items, metric }: { ctx: RelationsContext; items: Array<{ userId: string; name: string; value: number }>; metric: (value: number) => string }): React.JSX.Element {
  if (items.length === 0) return <Text type="secondary" className="rel-small">暂无</Text>;
  const max = Math.max(1, ...items.map((item) => item.value));
  return (
    <ol className="rel-rank">
      {items.map((item, index) => (
        <li key={item.userId}>
          <button type="button" className="rel-rank-row" onClick={() => ctx.openMember(item.userId)}>
            <span className="rel-rank-no">{index + 1}</span>
            <span className="rel-avatar is-xs" aria-hidden="true" data-initial={item.name.slice(0, 1)} />
            <span className="rel-ellipsis rel-rank-name">{item.name}</span>
            <span className="rel-rank-bar" aria-hidden="true"><span style={{ width: `${(item.value / max) * 100}%` }} /></span>
            <span className="rel-rank-value">{metric(item.value)}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

function NetworkInsights({ ctx, graph }: Props) {
  const { stats, groups, profiles, bridges, mentions, reciprocal } = useMemo(() => {
    const network = memberNetwork(graph.edges);
    const communities = detectCommunities(network);
    const bridges = betweenness(network);
    const mentions = graph.edges.filter((edge) => edge.type === MENTION);
    return {
      stats: networkStats(network),
      groups: communityGroups(network, communities),
      profiles: memberProfiles(graph, communities, bridges),
      bridges, mentions, reciprocal: mutualMentionIds(mentions).size,
    };
  }, [graph]);

  const top = (key: "neighbors" | "incoming" | "bridge") => profiles
    .map((profile) => ({ userId: profile.userId, name: profile.name, value: profile[key] ?? 0 }))
    .filter((item) => item.value > 0)
    .sort((a, b) => b.value - a.value || a.userId.localeCompare(b.userId))
    .slice(0, 5);
  const senders = new Set(mentions.map((edge) => edge.subjectUserId));
  const receivers = new Set(mentions.map((edge) => edge.objectUserId));
  const rate = mentions.length ? `${Math.round(100 * reciprocal / mentions.length)}%` : "—";
  return <>
    <div className="rel-insights-top">
      <InsightPanel title="成员关系" extra={<Text type="secondary" className="rel-small">{graph.edges.length - mentions.length} 条记录</Text>}>
        <div className="rel-fact-grid">
          <div><span>涉及成员</span><strong>{stats.linkedCount} 人</strong></div>
          <div><span>成员对</span><strong>{stats.pairCount} 对</strong></div>
          <div><span>人均关联</span><strong>{stats.linkedCount ? `${stats.avgDegree.toFixed(1)} 人` : "—"}</strong></div>
          <div><span>连通分量</span><strong>{stats.componentCount}</strong></div>
          <div><span>最大分量</span><strong>{stats.largestComponent} 人</strong></div>
          <div><span>连接密度</span><strong>{stats.linkedCount ? `${(stats.density * 100).toFixed(1)}%` : "—"}</strong></div>
        </div>
        <Text type="secondary" className="rel-small">只统计有成员关系的双方。同一对只连接一次，提及和 Bot 来往单独统计。</Text>
      </InsightPanel>
      <InsightPanel title="成员提及" extra={<Text type="secondary" className="rel-small">{mentions.length} 条有向记录</Text>}>
        <div className="rel-fact-grid">
          <div><span>提及他人</span><strong>{senders.size} 人</strong></div>
          <div><span>被提及</span><strong>{receivers.size} 人</strong></div>
          <div><span>双向提及率</span><strong>{rate}</strong></div>
        </div>
        <Text type="secondary" className="rel-small">{mentions.length
          ? `${mentions.length} 条提及记录中，${reciprocal} 条有对应的反向提及。按方向计数，同一方向多次提及只算一条。`
          : "当前范围内没有成员间的提及记录。"}</Text>
      </InsightPanel>
    </div>
    <div className="rel-insights-people">
      <InsightPanel title="关联人数" extra={<Text type="secondary" className="rel-small">成员关系</Text>}>
        <PersonList ctx={ctx} items={top("neighbors")} metric={(value) => `${value} 人`} />
      </InsightPanel>
      <InsightPanel title="路径中介" extra={<Text type="secondary" className="rel-small">无向介数</Text>}>
        {bridges
          ? <PersonList ctx={ctx} items={top("bridge")} metric={(value) => value.toFixed(1)} />
          : <Text type="secondary">关联成员超过 {BRIDGE_NODE_LIMIT} 人，已跳过介数计算。</Text>}
        {bridges && <Text type="secondary" className="rel-small">统计其他成员之间经过此人的最短路径。多条等长路径平分权重。</Text>}
      </InsightPanel>
      <InsightPanel title="被多少人提及" extra={<Text type="secondary" className="rel-small">提及者去重</Text>}>
        <PersonList ctx={ctx} items={top("incoming")} metric={(value) => `${value} 人`} />
      </InsightPanel>
    </div>
    <InsightPanel title={`关系分组 · ${groups.length}`} extra={<Button size="small" onClick={() => ctx.setView("graph")}>查看图谱</Button>}>
      <Text type="secondary" className="rel-small">按成员间的连接自动分组，仅供探索。筛选条件或记录变化时，分组也会变化。</Text>
        {groups.length === 0 ? <Text type="secondary">暂无可显示的分组</Text> : (
          <div className="rel-community-grid">
            <PagedRows rows={groups} phoneSize={1} desktopSize={8}>{(items) => items.map((community) => (
              <div key={community.index} className="rel-community" style={{ "--rel-community": communityColor(community.index) } as React.CSSProperties}>
                <div className="rel-community-head">
                  <span className="rel-community-swatch" />
                  <Text strong>分组 {community.index + 1}</Text>
                  <Text type="secondary" className="rel-small">{community.members.length} 人 · {community.pairs} 对组内连接</Text>
                </div>
                <div className="rel-community-members">
                  {community.members.slice(0, 10).map((userId) => (
                    <button key={userId} type="button" className="rel-community-member" onClick={() => ctx.openMember(userId)}>
                      <span className="rel-avatar is-xs" aria-hidden="true" data-initial={ctx.nameOf(userId).slice(0, 1)} />
                      <span className="rel-ellipsis" title={ctx.nameOf(userId)}>{ctx.nameOf(userId)}</span>
                    </button>
                  ))}
                  {community.members.length > 10 && <Text type="secondary" className="rel-small">等 {community.members.length} 人</Text>}
                </div>
              </div>
            ))}</PagedRows>
          </div>
        )}
    </InsightPanel>
  </>;
}

const topics = [
  ["story", "群近况"], ["network", "成员网络"], ["review", "待复核"], ["records", "记录分布"],
];

export function RelationInsightsView({ ctx, graph }: Props) {
  const phone = useAgentPhone();
  const [params, setParams] = useSearchParams();
  const requested = params.get("relations.topic");
  const topic = topics.find(([key]) => key === requested)?.[0] ?? "story";
  const setTopic = (value: string) => setParams((current) => {
    const next = new URLSearchParams(current);
    next.set("relations.topic", value);
    return next;
  }, { replace: true });
  const show = (key: string) => !phone || topic === key;
  const { edges, meta } = graph;
  const story = <GroupPerspective ctx={ctx} graph={graph} />;
  if (!edges.length) return <>{story}<Empty description="暂无符合条件的成员间关系" /></>;
  return <div className="rel-insights">
    {phone && <AgentViews label="洞察内容" value={topic} onChange={setTopic} views={topics} />}
    {topic === "review" && <ReviewQueue ctx={ctx} edges={edges} />}
    {show("story") && story}
    {show("network") && (meta.relationTruncated
      ? <Text type="secondary">关系记录不完整，暂不计算网络结构、分组和双向提及率。</Text>
      : <NetworkInsights ctx={ctx} graph={graph} />)}
    {!phone && topic !== "review" && <ReviewQueue ctx={ctx} edges={edges} />}
    {show("records") && <Distributions ctx={ctx} edges={edges} />}
  </div>;
}
