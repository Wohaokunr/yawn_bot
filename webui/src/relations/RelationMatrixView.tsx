// 有向记录按行指向列。无方向关系映射到两侧，共用同一条源记录。
import { Empty, Segmented, Tooltip, Typography } from "antd";
import { useMemo, useState } from "react";
import { relationTypeColor, relationTypeLabel } from "../relation-meta";
import type { AgentRelationGraph, AgentRelationItem } from "../types";
import { communityColor, detectCommunities, memberNetwork } from "./analysis/network";
import { matrixMembers, memberProfiles } from "./analysis/profiles";
import { directionMark, SYMMETRIC_RELATION_TYPES } from "./analysis/records";
import type { RelationsContext } from "./relations-context";

const { Text } = Typography;

export function RelationMatrixView({ ctx, graph }: { ctx: RelationsContext; graph: AgentRelationGraph }): React.JSX.Element {
  const [limit, setLimit] = useState(24);
  const [hover, setHover] = useState<{ row: number; col: number } | null>(null);
  const { edges } = graph;
  const members = useMemo(() => {
    const communities = graph.meta.relationTruncated ? undefined : detectCommunities(memberNetwork(edges));
    return matrixMembers(memberProfiles(graph, communities), limit);
  }, [graph, edges, limit]);

  const cells = useMemo(() => {
    const map = new Map<string, AgentRelationItem[]>();
    const add = (key: string, edge: AgentRelationItem) => {
      const bucket = map.get(key) ?? [];
      if (!bucket.some((item) => item.type === edge.type)) bucket.push(edge);
      map.set(key, bucket);
    };
    for (const edge of edges) {
      add(`${edge.subjectUserId}>${edge.objectUserId}`, edge);
      if (SYMMETRIC_RELATION_TYPES.has(edge.type)) add(`${edge.objectUserId}>${edge.subjectUserId}`, edge);
    }
    return map;
  }, [edges]);

  const shownTypes = useMemo(() => {
    const ids = new Set(members.map((member) => member.userId));
    return [...new Set(edges.filter((edge) => ids.has(edge.subjectUserId) && ids.has(edge.objectUserId)).map((edge) => edge.type))]
      .sort((a, b) => a.localeCompare(b, "zh-Hans-CN"));
  }, [members, edges]);

  if (members.length < 2) return <Empty description="至少需要两位有关系的成员才能画矩阵" />;

  return (
    <div className="rel-matrix-view">
      <div className="rel-subbar">
        <Text type="secondary" className="rel-small">有向记录从行指向列，无方向关系在两侧显示。点击查看记录。</Text>
        <span className="rel-grow" />
        {graph.nodes.length > 16 && <Segmented
          size="small"
          value={limit}
          onChange={(value) => setLimit(Number(value))}
          options={[{ value: 16, label: "前 16" }, { value: 24, label: "前 24" }, { value: 40, label: "前 40" }]}
        />}
      </div>
      <div className="rel-matrix-scroll" onPointerLeave={() => setHover(null)}>
        <table className="rel-matrix" style={{ "--rel-matrix-n": members.length } as React.CSSProperties}>
          <thead>
            <tr>
              <th className="rel-matrix-corner" scope="col"><span>谁 → 对谁</span></th>
              {members.map((member, col) => (
                <th key={member.userId} scope="col" className={hover?.col === col ? "is-hover" : undefined}>
                  <button type="button" className="rel-matrix-colhead" onClick={() => ctx.openMember(member.userId)} title={member.name}>
                    <span className="rel-matrix-dot" style={{ background: communityColor(member.community) }} />
                    <span className="rel-matrix-colname">{member.name}</span>
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {members.map((rowMember, row) => (
              <tr key={rowMember.userId}>
                <th scope="row" className={hover?.row === row ? "is-hover" : undefined}>
                  <button type="button" className="rel-matrix-rowhead" onClick={() => ctx.openMember(rowMember.userId)} title={rowMember.name}>
                    <span className="rel-matrix-dot" style={{ background: communityColor(rowMember.community) }} />
                    <span className="rel-ellipsis">{rowMember.name}</span>
                    <span className="rel-matrix-deg">{rowMember.total}</span>
                  </button>
                </th>
                {members.map((colMember, col) => {
                  const list = cells.get(`${rowMember.userId}>${colMember.userId}`) ?? [];
                  const crosshair = hover && (hover.row === row || hover.col === col);
                  if (row === col) return <td key={colMember.userId} className="rel-matrix-self" aria-hidden="true" />;
                  if (list.length === 0) {
                    return <td key={colMember.userId} className={crosshair ? "is-cross" : undefined} onPointerEnter={() => setHover({ row, col })} />;
                  }
                  const best = Math.max(...list.map((edge) => edge.confidence));
                  const background = list.length === 1
                    ? relationTypeColor(list[0].type)
                    : `linear-gradient(135deg, ${list.map((edge, index) => `${relationTypeColor(edge.type)} ${(index / list.length) * 100}% ${((index + 1) / list.length) * 100}%`).join(", ")})`;
                  return (
                    <td key={colMember.userId} className={`has-edge${crosshair ? " is-cross" : ""}`} onPointerEnter={() => setHover({ row, col })}>
                      <Tooltip
                        title={<div className="rel-matrix-tip">
                          {list.map((edge) => (
                            <div key={edge.id}>{rowMember.name} {directionMark(edge.type)} {colMember.name} · {relationTypeLabel(edge.type)} · {Math.round(edge.confidence * 100)}%{edge.note ? ` · ${edge.note}` : ""}</div>
                          ))}
                        </div>}
                      >
                        <button
                          type="button"
                          className="rel-matrix-cell"
                          style={{ background, opacity: 0.35 + best * 0.65 }}
                          aria-label={`${rowMember.name} 对 ${colMember.name}：${list.map((edge) => edge.type).join("、")}`}
                          onClick={() => ctx.openEdge(list[0])}
                        />
                      </Tooltip>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="rel-matrix-legend">
        {shownTypes.map((type) => (
          <span key={type} className="rel-legend-item"><span className="rel-type-dot" style={{ background: relationTypeColor(type) }} />{relationTypeLabel(type)}</span>
        ))}
        <span className="rel-legend-item rel-matrix-legend-scale">
          浅<span className="rel-matrix-scale" aria-hidden="true" />深 = 置信度
        </span>
      </div>
    </div>
  );
}
