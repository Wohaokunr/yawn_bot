import { Typography } from "antd";
import { PagedRows } from "../../agent-workspace/PagedRows";
import { RELATION_SOURCE_META } from "../../agent-meta";
import { relationTypeColor, relationTypeLabel } from "../../relation-meta";
import type { AgentRelationItem } from "../../types";
import { communityColor } from "../analysis/network";
import { FRESHNESS_LABEL } from "../analysis/records";
import { confidenceHistogram, freshnessBuckets, lastSeenBuckets, typeStats } from "../analysis/review";
import { DistributionBar, InsightPanel, Meter, MiniBars } from "../RelationCharts";
import type { RelationsContext } from "../relations-context";

const { Text } = Typography;

export function Distributions({ ctx, edges }: { ctx: RelationsContext; edges: AgentRelationItem[] }) {
  const histogram = confidenceHistogram(edges);
  const now = Date.now();
  const weeks = lastSeenBuckets(edges, now);
  const weekLabels = weeks.map((_, index) => {
    const start = (weeks.length - index - 1) * 7;
    return start ? `${start}–${start + 6} 天前` : "近 7 天";
  });
  const freshness = freshnessBuckets(edges, now);
  const types = typeStats(edges);
  const sources = new Map<string, number>();
  for (const edge of edges) if (edge.sourceKind) sources.set(edge.sourceKind, (sources.get(edge.sourceKind) ?? 0) + 1);

  return (
      <div className="rel-insights-charts">
        <InsightPanel title="记录类型">
          <div className="rel-type-table" role="table" aria-label="关系类型统计">
            <div className="rel-type-table-row is-head" role="row">
              <span role="columnheader">类型</span><span role="columnheader">条数</span><span role="columnheader">平均置信</span><span role="columnheader">成员对</span>
            </div>
            <PagedRows rows={types}>{(items) => items.map((item) => (
              <button key={item.type} type="button" role="row" className="rel-type-table-row" onClick={() => ctx.patchFilters({ type: ctx.filters.type === item.type ? "" : item.type })}>
                <span role="cell"><span className="rel-type-dot" style={{ background: relationTypeColor(item.type) }} />{relationTypeLabel(item.type)}</span>
                <span role="cell" className="rel-num">{item.count}</span>
                <span role="cell"><Meter value={item.avgConfidence} label={`${relationTypeLabel(item.type)} 平均置信`} color={relationTypeColor(item.type)} /></span>
                <span role="cell" className="rel-num">{item.pairs}</span>
              </button>
            ))}</PagedRows>
          </div>
        </InsightPanel>
        <InsightPanel title="置信度分布">
          <MiniBars
            ariaLabel="置信度直方图"
            values={histogram}
            labels={histogram.map((_, index) => `${index * 10}–${index * 10 + 10}%`)}
            color={(index) => (index < 4 ? "var(--rel-bad)" : index < 7 ? "var(--rel-warn)" : "var(--rel-good)")}
            formatTip={(value, index) => `置信 ${index * 10}–${index * 10 + 10}%：${value} 条`}
          />
          <div className="rel-axis"><span>0%</span><span>50%</span><span>100%</span></div>
        </InsightPanel>
        <InsightPanel title="最后记录时间">
          <MiniBars
            ariaLabel="每条记录最后一次出现的时间分布"
            values={weeks}
            labels={weekLabels}
            highlightLast
            formatTip={(value, index) => `${weekLabels[index]} · ${value} 条`}
          />
          <div className="rel-axis"><span>83 天前</span><span>近 7 天</span></div>
          <Text className="rel-small" type="secondary">每条记录只计一次，超过 12 周的记录未画出。</Text>
        </InsightPanel>
        <InsightPanel title="距今时长">
          <DistributionBar
            ariaLabel="关系新鲜度分布"
            height={12}
            items={freshness.map((item) => ({ key: item.tier, label: FRESHNESS_LABEL[item.tier], count: item.count, color: `var(--rel-fresh-${item.tier})` }))}
          />
          <div className="rel-fresh-legend">
            {freshness.map((item) => (
              <span key={item.tier} className="rel-legend-item"><span className={`rel-fresh-dot is-${item.tier}`} />{FRESHNESS_LABEL[item.tier]} {item.count}</span>
            ))}
          </div>
          {!ctx.readOnly && sources.size > 0 && (
            <>
              <div className="rel-section-title rel-mt">来源</div>
              <DistributionBar
                ariaLabel="关系来源分布"
                items={[...sources.entries()].map(([source, count], index) => ({ key: source, label: RELATION_SOURCE_META[source]?.label ?? source, count, color: communityColor(index + 1) }))}
              />
              <div className="rel-fresh-legend">
                {[...sources.entries()].map(([source, count], index) => (
                  <span key={source} className="rel-legend-item"><span className="rel-type-dot" style={{ background: communityColor(index + 1) }} />{RELATION_SOURCE_META[source]?.label ?? source} {count}</span>
                ))}
              </div>
            </>
          )}
        </InsightPanel>
      </div>
  );
}
