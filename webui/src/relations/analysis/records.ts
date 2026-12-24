import type { AgentRelationGraph, AgentRelationItem } from "../../types";
import type { RelationFilters } from "../relations-context";

const DAY_MS = 86_400_000;

// 与后端 group_insights.relations 的方向规则一致，历史镜像只保留为原始记录。
export const RELATION_TYPE_PRESETS = ["好友", "死党", "情侣", "伴侣", "亲属", "师徒", "同事", "同学", "搭子", "对立"];
export const SYMMETRIC_RELATION_TYPES = new Set(RELATION_TYPE_PRESETS.filter((type) => type !== "师徒"));
export const MENTION = "mentions";

export function canReverse(type: string): boolean {
  return !!type && type !== MENTION && !SYMMETRIC_RELATION_TYPES.has(type);
}

export function directionMark(type: string, reverse = false, outgoing = true): string {
  return SYMMETRIC_RELATION_TYPES.has(type) ? "—" : reverse ? "⇄" : outgoing ? "→" : "←";
}

export function relationSentence(subject: string, type: string, object: string): string {
  if (type === MENTION) return `${subject} 曾 @ ${object}`;
  if (type === "师徒") return `${subject} 是 ${object} 的师父`;
  if (SYMMETRIC_RELATION_TYPES.has(type)) return `${subject} 与 ${object} 的关系记录为${type}`;
  return `${subject} → ${object} · ${type}`;
}

export function pairKey(a: string, b: string): string {
  return a < b ? `${a}|${b}` : `${b}|${a}`;
}

export const LOW_CONFIDENCE = 0.4;
export const STALE_DAYS = 60;

export type ConfidenceTier = "high" | "mid" | "low";
export type FreshnessTier = "fresh" | "recent" | "aging" | "stale" | "unknown";

export function confidenceTier(confidence: number): ConfidenceTier {
  if (confidence >= 0.75) return "high";
  if (confidence >= LOW_CONFIDENCE) return "mid";
  return "low";
}

export const CONFIDENCE_TIER_LABEL: Record<ConfidenceTier, string> = {
  high: "较高",
  mid: "中等",
  low: "较低",
};

export function daysSince(iso: string | null | undefined, now = Date.now()): number | null {
  if (!iso) return null;
  const time = Date.parse(iso);
  if (Number.isNaN(time)) return null;
  return Math.max(0, (now - time) / DAY_MS);
}

export function freshnessTier(iso: string | null | undefined, now = Date.now()): FreshnessTier {
  const days = daysSince(iso, now);
  if (days === null) return "unknown";
  if (days < 7) return "fresh";
  if (days < 30) return "recent";
  if (days < STALE_DAYS) return "aging";
  return "stale";
}

export const FRESHNESS_LABEL: Record<FreshnessTier, string> = {
  fresh: "7 天内",
  recent: "7–29 天",
  aging: "30–59 天",
  stale: "至少 60 天",
  unknown: "未知",
};

// 中文相对时间：刚刚 / N 分钟前 / N 小时前 / 昨天 / N 天前 / N 个月前 / N 年前。
export function relativeTime(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "—";
  const time = Date.parse(iso);
  if (Number.isNaN(time)) return "—";
  const diff = now - time;
  if (diff < 0) return "刚刚";
  const minutes = Math.floor(diff / 60_000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  if (days === 1) return "昨天";
  if (days < 30) return `${days} 天前`;
  if (days < 365) return `${Math.floor(days / 30)} 个月前`;
  return `${Math.floor(days / 365)} 年前`;
}

// 只计筛选后仍可见、且服务端确认属于同一接收方的反向提及。
export function mutualMentionIds(edges: AgentRelationItem[]): Set<string> {
  const mentions = edges.filter((edge) => edge.type === MENTION);
  const ids = new Set(mentions.map((edge) => edge.id));
  return new Set(mentions.filter((edge) => edge.reverseId && ids.has(edge.reverseId)).map((edge) => edge.id));
}

// 和列表相同，编号精确匹配，昵称及群名片模糊匹配。
export function filterEdges(graph: AgentRelationGraph, filter: Partial<RelationFilters>): AgentRelationItem[] {
  const keyword = filter.search?.trim().toLowerCase();
  let matches: Set<string> | undefined;
  if (keyword) {
    matches = /^-?\d+$/.test(keyword)
      ? new Set([keyword])
      : new Set(graph.nodes.filter((node) =>
          node.nickname.toLowerCase().includes(keyword) || node.groupNickname?.toLowerCase().includes(keyword),
        ).map((node) => node.userId));
  }
  return graph.edges.filter((edge) => {
    if (filter.type && filter.type !== edge.type) return false;
    if (filter.minConfidence != null && edge.confidence < filter.minConfidence) return false;
    if (filter.maxConfidence != null && edge.confidence > filter.maxConfidence) return false;
    if (filter.source && edge.sourceKind !== filter.source) return false;
    if (filter.member && edge.subjectUserId !== filter.member && edge.objectUserId !== filter.member) return false;
    if (matches && !matches.has(edge.subjectUserId) && !matches.has(edge.objectUserId)) return false;
    return true;
  });
}
