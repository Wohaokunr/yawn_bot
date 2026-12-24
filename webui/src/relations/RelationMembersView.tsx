// 成员视图：以人为中心的关系卡片墙，可搜索、排序、看社群归属与桥梁角色。
import { PagedRows } from "../agent-workspace/PagedRows";
import { AgentViews } from "../agent-workspace/AgentSheet";
import { Empty, Input, Switch, Tooltip, Typography } from "antd";
import { useMemo, useState } from "react";
import { relationTypeColor, relationTypeLabel } from "../relation-meta";
import type { AgentRelationGraph } from "../types";
import { roleTag } from "./MemberPicker";
import { betweenness, communityColor, detectCommunities, memberNetwork } from "./analysis/network";
import { memberProfiles, sortMemberProfiles, type MemberSort } from "./analysis/profiles";
import { relativeTime } from "./analysis/records";
import type { RelationsContext } from "./relations-context";

const { Text } = Typography;

export function RelationMembersView({ ctx, graph }: { ctx: RelationsContext; graph: AgentRelationGraph }): React.JSX.Element {
  const [keyword, setKeyword] = useState("");
  const [sort, setSort] = useState<MemberSort>("degree");
  const [showIsolated, setShowIsolated] = useState(false);
  const filters = ctx.filters;

  const { profiles, bridges } = useMemo(() => {
    if (graph.meta.relationTruncated) return { profiles: memberProfiles(graph), bridges: null };
    const network = memberNetwork(graph.edges);
    const bridges = betweenness(network);
    return { profiles: memberProfiles(graph, detectCommunities(network), bridges), bridges };
  }, [graph]);

  // 桥梁成员：介数排名前 10% 且大于 0。
  const bridgeThreshold = useMemo(() => {
    const values = [...(bridges?.values() ?? [])].filter((value) => value > 0).sort((a, b) => b - a);
    return values[Math.max(0, Math.floor(values.length * 0.1) - 1)] ?? Infinity;
  }, [bridges]);

  const visible = useMemo(() => {
    const term = keyword.trim().toLowerCase();
    const list = profiles.filter((profile) => {
      if (!showIsolated && profile.total === 0) return false;
      if (term && !profile.name.toLowerCase().includes(term) && !profile.userId.includes(term)) return false;
      return true;
    });
    return sortMemberProfiles(list, !bridges && sort === "bridge" ? "degree" : sort);
  }, [profiles, keyword, showIsolated, sort, bridges]);
  const maxTotal = Math.max(1, ...visible.map((profile) => profile.total));

  return (
    <div className="rel-members-view">
      <div className="rel-subbar">
        <Input.Search
          allowClear
          placeholder="在成员里找人"
          className="rel-subbar-search"
          onChange={(event) => setKeyword(event.target.value)}
        />
        <AgentViews label="成员排序" value={!bridges && sort === "bridge" ? "degree" : sort} onChange={(value) => setSort(value as MemberSort)}
          views={[["degree", "关联人数"], ["incoming", "提及者人数"], ...(bridges ? [["bridge", "介数"]] : []), ["confidence", "平均置信度"], ["recent", "最近记录"], ["name", "名字"]]} />
        {!ctx.readOnly && (
          <label className="rel-inline-switch">
            <Switch size="small" checked={showIsolated} onChange={setShowIsolated} />含无关系成员
          </label>
        )}
        <span className="rel-grow" />
        <Text type="secondary" className="rel-small">{visible.length} 人 · 提及按对方人数去重</Text>
      </div>
      {visible.length === 0 ? (
        <Empty description={keyword || filters.search ? "没有找到这位成员" : "暂无有关系记录的成员"} />
      ) : (
        <PagedRows rows={visible} phoneSize={4} desktopSize={60} key={keyword + ":" + sort}>{(rows) => <div className="rel-member-grid">
          {rows.map((profile) => {
            const color = communityColor(profile.community);
            const isBridge = profile.bridge !== null && profile.bridge >= bridgeThreshold;
            return (
              <button
                key={profile.userId}
                type="button"
                className="rel-member-card"
                style={{ "--rel-community": color } as React.CSSProperties}
                onClick={() => ctx.openMember(profile.userId)}
                aria-label={`${profile.name}，${profile.total} 条关系`}
              >
                <div className="rel-member-card-head">
                  <span className="rel-avatar" aria-hidden="true" data-initial={profile.name.slice(0, 1)} />
                  <div className="rel-member-card-title">
                    <span className="rel-member-card-name">{profile.name}</span>
                    <span className="rel-mono rel-member-card-id">{profile.userId}</span>
                  </div>
                  {roleTag(profile.role)}
                  {isBridge && <Tooltip title="在当前成员关系中介数较高"><span className="rel-badge-bridge">介数较高</span></Tooltip>}
                </div>
                <div className="rel-member-card-bar" aria-hidden="true">
                  <span style={{ width: `${(profile.total / maxTotal) * 100}%` }} />
                </div>
                <div className="rel-member-card-stats">
                  <span><strong>{profile.neighbors}</strong> 关联</span>
                  <span><strong>{profile.outgoing}</strong> 提及</span>
                  <span><strong>{profile.incoming}</strong> 被提及</span>
                  <span><strong>{profile.mutual}</strong> 双向提及</span>
                </div>
                {profile.types.length > 0 && (
                  <div className="rel-member-card-types">
                    {profile.types.slice(0, 4).map((item) => (
                      <span key={item.type} className="rel-type-chip" style={{ "--rel-type-color": relationTypeColor(item.type) } as React.CSSProperties}>
                        {relationTypeLabel(item.type)} {item.count}
                      </span>
                    ))}
                    {profile.types.length > 4 && <span className="rel-type-chip is-more">+{profile.types.length - 4}</span>}
                  </div>
                )}
                <div className="rel-member-card-foot">
                  {profile.highestConfidence
                    ? <span className="rel-ellipsis">最高置信记录 · {ctx.nameOf(profile.highestConfidence.otherId)} · {Math.round(profile.highestConfidence.edge.confidence * 100)}%</span>
                    : <span className="rel-ellipsis">还没有关系记录</span>}
                  <span className="rel-member-card-time">{relativeTime(profile.lastSeenAt)}</span>
                </div>
              </button>
            );
          })}
        </div>}</PagedRows>
      )}
    </div>
  );
}
