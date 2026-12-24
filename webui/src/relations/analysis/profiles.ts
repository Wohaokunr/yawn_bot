import { isAgentNode, nodeDisplayName } from "../../relation-meta";
import type { AgentRelationGraph, AgentRelationItem } from "../../types";
import { MENTION, mutualMentionIds } from "./records";

export interface MemberRelationProfile {
  userId: string;
  name: string;
  role: string;
  outgoing: number;
  incoming: number;
  total: number;
  neighbors: number;
  mutual: number;
  avgConfidence: number;
  types: Array<{ type: string; count: number }>;
  highestConfidence: { edge: AgentRelationItem; otherId: string } | null;
  lastSeenAt: string | null;
  community: number | undefined;
  bridge: number | null;
}

export function memberProfiles(
  graph: AgentRelationGraph,
  communities: Map<string, number> = new Map(),
  bridges: Map<string, number> | null = null,
): MemberRelationProfile[] {
  const nodeById = new Map(graph.nodes.map((node) => [node.userId, node]));
  const mutual = mutualMentionIds(graph.edges);
  const byMember = new Map<string, AgentRelationItem[]>();
  for (const edge of graph.edges) {
    if (edge.sourceKind === "bot_contact" || edge.subjectUserId === edge.objectUserId) continue;
    for (const id of [edge.subjectUserId, edge.objectUserId]) {
      const bucket = byMember.get(id);
      if (bucket) bucket.push(edge);
      else byMember.set(id, [edge]);
    }
  }
  const ids = new Set([...graph.nodes.filter((node) => !isAgentNode(node.userId)).map((node) => node.userId), ...byMember.keys()]);
  return [...ids].map((userId) => {
    const node = nodeById.get(userId);
    const list = byMember.get(userId) ?? [];
    const typeCounts = new Map<string, number>();
    const neighborIds = new Set<string>();
    const incoming = new Set<string>();
    const outgoing = new Set<string>();
    const reciprocal = new Set<string>();
    let highestConfidence: MemberRelationProfile["highestConfidence"] = null;
    let confidenceSum = 0;
    let lastSeenAt: string | null = null;
    for (const edge of list) {
      typeCounts.set(edge.type, (typeCounts.get(edge.type) ?? 0) + 1);
      const otherId = edge.subjectUserId === userId ? edge.objectUserId : edge.subjectUserId;
      if (edge.type === MENTION) {
        (edge.subjectUserId === userId ? outgoing : incoming).add(otherId);
        if (mutual.has(edge.id)) reciprocal.add(otherId);
      } else {
        neighborIds.add(otherId);
      }
      confidenceSum += edge.confidence;
      if (!highestConfidence || edge.confidence > highestConfidence.edge.confidence) highestConfidence = { edge, otherId };
      if (edge.lastSeenAt && (!lastSeenAt || edge.lastSeenAt > lastSeenAt)) lastSeenAt = edge.lastSeenAt;
    }
    return {
      userId,
      name: nodeDisplayName(node, userId),
      role: node?.role ?? "member",
      outgoing: outgoing.size,
      incoming: incoming.size,
      total: list.length,
      neighbors: neighborIds.size,
      mutual: reciprocal.size,
      avgConfidence: list.length ? confidenceSum / list.length : 0,
      types: [...typeCounts.entries()].map(([type, count]) => ({ type, count })).sort((a, b) => b.count - a.count || a.type.localeCompare(b.type, "zh-Hans-CN")),
      highestConfidence,
      lastSeenAt,
      community: communities.get(userId),
      bridge: bridges?.get(userId) ?? null,
    };
  });
}

export type MemberSort = "degree" | "incoming" | "confidence" | "recent" | "bridge" | "name";

export function sortMemberProfiles(profiles: MemberRelationProfile[], sort: MemberSort): MemberRelationProfile[] {
  const by: Record<MemberSort, (a: MemberRelationProfile, b: MemberRelationProfile) => number> = {
    degree: (a, b) => b.neighbors - a.neighbors || b.total - a.total,
    incoming: (a, b) => b.incoming - a.incoming,
    confidence: (a, b) => b.avgConfidence - a.avgConfidence,
    recent: (a, b) => (b.lastSeenAt ?? "").localeCompare(a.lastSeenAt ?? ""),
    bridge: (a, b) => (b.bridge ?? 0) - (a.bridge ?? 0),
    name: (a, b) => a.name.localeCompare(b.name, "zh-Hans-CN"),
  };
  return [...profiles].sort((a, b) => by[sort](a, b) || a.userId.localeCompare(b.userId));
}

// 矩阵视图成员顺序：取关系最多的 limit 人，同社群相邻、社群内按度数降序。
export function matrixMembers(
  profiles: MemberRelationProfile[],
  limit: number,
): MemberRelationProfile[] {
  const top = [...profiles].filter((profile) => profile.total > 0).sort((a, b) => b.total - a.total || a.userId.localeCompare(b.userId)).slice(0, limit);
  return top.sort((a, b) => (a.community ?? 999) - (b.community ?? 999) || b.total - a.total || a.userId.localeCompare(b.userId));
}
