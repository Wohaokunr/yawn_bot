import type { AgentRelationItem } from "../../types";
import { daysSince, freshnessTier, LOW_CONFIDENCE, pairKey, STALE_DAYS, type FreshnessTier } from "./records";

// 亲密类型与“对立”同时出现在同一对成员之间视为冲突。
const POSITIVE_RELATION_TYPES = new Set(["好友", "死党", "情侣", "伴侣", "亲属", "搭子"]);

export interface RelationConflict {
  key: string;
  a: string;
  b: string;
  edges: AgentRelationItem[];
  reason: string;
}

// 同一对成员既有亲密关系又有“对立”。
export function detectConflicts(edges: AgentRelationItem[]): RelationConflict[] {
  const byPair = new Map<string, AgentRelationItem[]>();
  for (const edge of edges) {
    const key = pairKey(edge.subjectUserId, edge.objectUserId);
    const bucket = byPair.get(key);
    if (bucket) bucket.push(edge);
    else byPair.set(key, [edge]);
  }
  const result: RelationConflict[] = [];
  for (const [key, list] of byPair) {
    const positive = list.filter((edge) => POSITIVE_RELATION_TYPES.has(edge.type));
    const hostile = list.filter((edge) => edge.type === "对立");
    if (positive.length && hostile.length) {
      const [a, b] = key.split("|");
      result.push({ key, a, b, edges: [...positive, ...hostile], reason: `${[...new Set(positive.map((edge) => edge.type))].join("、")} 与 对立 并存` });
    }
  }
  return result.sort((x, y) => x.key.localeCompare(y.key));
}

export function staleEdges(edges: AgentRelationItem[], now = Date.now(), days = STALE_DAYS): AgentRelationItem[] {
  return edges
    .filter((edge) => (daysSince(edge.lastSeenAt, now) ?? 0) >= days)
    .sort((a, b) => (a.lastSeenAt ?? "").localeCompare(b.lastSeenAt ?? ""));
}

export function lowConfidenceEdges(edges: AgentRelationItem[], threshold = LOW_CONFIDENCE): AgentRelationItem[] {
  return edges.filter((edge) => edge.confidence < threshold).sort((a, b) => a.confidence - b.confidence);
}

export function reviewQueues(edges: AgentRelationItem[], now = Date.now()) {
  const low = lowConfidenceEdges(edges);
  const stale = staleEdges(edges, now);
  const review = [...new Set([...low, ...stale])];
  return { review, low, stale, conflicts: detectConflicts(edges) };
}

export function confidenceHistogram(edges: AgentRelationItem[], bins = 10): number[] {
  const result = new Array<number>(bins).fill(0);
  for (const edge of edges) {
    const clamped = Math.min(Math.max(edge.confidence, 0), 1);
    result[Math.min(bins - 1, Math.floor(clamped * bins))] += 1;
  }
  return result;
}

export function freshnessBuckets(edges: AgentRelationItem[], now = Date.now()): Array<{ tier: FreshnessTier; count: number }> {
  const order: FreshnessTier[] = ["fresh", "recent", "aging", "stale", "unknown"];
  const counts = new Map<FreshnessTier, number>(order.map((tier) => [tier, 0]));
  for (const edge of edges) {
    const tier = freshnessTier(edge.lastSeenAt, now);
    counts.set(tier, (counts.get(tier) ?? 0) + 1);
  }
  return order.map((tier) => ({ tier, count: counts.get(tier) ?? 0 })).filter((item) => item.tier !== "unknown" || item.count > 0);
}

// 只持有每条记录的最后观测时刻。每条至多进入一个滚动七日区间。
export function lastSeenBuckets(edges: AgentRelationItem[], now = Date.now(), weeks = 12): number[] {
  const result = new Array<number>(weeks).fill(0);
  for (const edge of edges) {
    const days = daysSince(edge.lastSeenAt, now);
    if (days === null) continue;
    const index = weeks - 1 - Math.floor(days / 7);
    if (index >= 0) result[index] += 1;
  }
  return result;
}

export interface TypeStat {
  type: string;
  count: number;
  avgConfidence: number;
  pairs: number;
}

export function typeStats(edges: AgentRelationItem[]): TypeStat[] {
  const map = new Map<string, { count: number; confidence: number; pairs: Set<string> }>();
  for (const edge of edges) {
    const entry = map.get(edge.type) ?? { count: 0, confidence: 0, pairs: new Set<string>() };
    entry.count += 1;
    entry.confidence += edge.confidence;
    entry.pairs.add(pairKey(edge.subjectUserId, edge.objectUserId));
    map.set(edge.type, entry);
  }
  return [...map.entries()]
    .map(([type, entry]) => ({ type, count: entry.count, avgConfidence: entry.confidence / entry.count, pairs: entry.pairs.size }))
    .sort((a, b) => b.count - a.count || a.type.localeCompare(b.type, "zh-Hans-CN"));
}
