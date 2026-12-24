import type { AgentRelationItem } from "../../types";
import { MENTION, pairKey } from "./records";

type Adjacency = Map<string, Set<string>>;

// 路径查询按当前显示的边走。成员网络只用成员关系，同一对只连接一次。
function buildAdjacency(edges: AgentRelationItem[]): Adjacency {
  const adjacency: Adjacency = new Map();
  const link = (a: string, b: string) => {
    const neighbors = adjacency.get(a) ?? new Set<string>();
    neighbors.add(b);
    adjacency.set(a, neighbors);
  };
  for (const { subjectUserId: a, objectUserId: b } of edges) {
    if (a === b) continue;
    link(a, b);
    link(b, a);
  }
  return adjacency;
}

export function memberNetwork(edges: AgentRelationItem[]): Adjacency {
  return buildAdjacency(edges.filter((edge) => edge.type !== MENTION && edge.sourceKind !== "bot_contact"));
}

function connectedComponents(adjacency: Adjacency): string[][] {
  const seen = new Set<string>();
  const components: string[][] = [];
  for (const start of [...adjacency.keys()].sort()) {
    if (seen.has(start)) continue;
    const component: string[] = [];
    const queue = [start];
    seen.add(start);
    for (let head = 0; head < queue.length; head += 1) {
      const current = queue[head];
      component.push(current);
      for (const next of adjacency.get(current) ?? []) {
        if (!seen.has(next)) {
          seen.add(next);
          queue.push(next);
        }
      }
    }
    components.push(component);
  }
  return components.sort((a, b) => b.length - a.length || a[0].localeCompare(b[0]));
}

// 先更新邻居较少的节点，避免桥接点先把一个标签传遍两侧。每个邻居一票，平票优先保留当前标签。
export function detectCommunities(adjacency: Adjacency, rounds = 12): Map<string, number> {
  const ordered = [...adjacency.keys()].sort((a, b) =>
    adjacency.get(a)!.size - adjacency.get(b)!.size || a.localeCompare(b),
  );
  const labels = new Map(ordered.map((id) => [id, id]));
  for (let round = 0; round < rounds; round += 1) {
    let changed = false;
    for (const id of ordered) {
      const neighbors = adjacency.get(id);
      if (!neighbors || neighbors.size === 0) continue;
      const scores = new Map<string, number>();
      for (const neighbor of neighbors) {
        const label = labels.get(neighbor) ?? neighbor;
        scores.set(label, (scores.get(label) ?? 0) + 1);
      }
      let best = labels.get(id) as string;
      let bestScore = scores.get(best) ?? -1;
      for (const [label, score] of [...scores.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
        if (score > bestScore) {
          best = label;
          bestScore = score;
        }
      }
      if (best !== labels.get(id)) {
        labels.set(id, best);
        changed = true;
      }
    }
    if (!changed) break;
  }
  const groups = new Map<string, string[]>();
  for (const [id, label] of labels) {
    const bucket = groups.get(label);
    if (bucket) bucket.push(id);
    else groups.set(label, [id]);
  }
  const ranked = [...groups.values()].sort((a, b) => b.length - a.length || a[0].localeCompare(b[0]));
  const result = new Map<string, number>();
  ranked.forEach((members, index) => members.forEach((id) => result.set(id, index)));
  return result;
}

// 低饱和社群色，与单一樱粉强调色并存时不抢戏。
export const COMMUNITY_COLORS = ["#e4558a", "#5b8def", "#3fa58a", "#d68b3a", "#8f6fd1", "#3aa3b8", "#c75f5f", "#7d9a3d", "#b5739d", "#6b7a99"];

export function communityColor(index: number | undefined): string {
  if (index === undefined || index < 0) return "#b8b5c0";
  return COMMUNITY_COLORS[index % COMMUNITY_COLORS.length];
}

// 无权 Brandes。只计算有成员关系的节点，跳过与介数为 0 要可区分。
export const BRIDGE_NODE_LIMIT = 400;
export function betweenness(adjacency: Adjacency): Map<string, number> | null {
  if (adjacency.size > BRIDGE_NODE_LIMIT) return null;
  const nodeIds = [...adjacency.keys()];
  const result = new Map<string, number>(nodeIds.map((id) => [id, 0]));
  for (const source of nodeIds) {
    const stack: string[] = [];
    const predecessors = new Map<string, string[]>();
    const sigma = new Map<string, number>([[source, 1]]);
    const distance = new Map<string, number>([[source, 0]]);
    const queue = [source];
    for (let head = 0; head < queue.length; head += 1) {
      const v = queue[head];
      stack.push(v);
      for (const w of adjacency.get(v) ?? []) {
        if (!distance.has(w)) {
          distance.set(w, (distance.get(v) as number) + 1);
          queue.push(w);
        }
        if (distance.get(w) === (distance.get(v) as number) + 1) {
          sigma.set(w, (sigma.get(w) ?? 0) + (sigma.get(v) ?? 0));
          const list = predecessors.get(w);
          if (list) list.push(v);
          else predecessors.set(w, [v]);
        }
      }
    }
    const delta = new Map<string, number>();
    while (stack.length) {
      const w = stack.pop() as string;
      for (const v of predecessors.get(w) ?? []) {
        const share = ((sigma.get(v) ?? 0) / (sigma.get(w) || 1)) * (1 + (delta.get(w) ?? 0));
        delta.set(v, (delta.get(v) ?? 0) + share);
      }
      if (w !== source) result.set(w, (result.get(w) ?? 0) + (delta.get(w) ?? 0));
    }
  }
  // 无向图每条最短路被两端各算一次。
  for (const [id, value] of result) result.set(id, value / 2);
  return result;
}

export function networkStats(adjacency: Adjacency) {
  const components = connectedComponents(adjacency);
  let degree = 0;
  for (const neighbors of adjacency.values()) degree += neighbors.size;
  const n = adjacency.size;
  return {
    linkedCount: n,
    pairCount: degree / 2,
    density: n > 1 ? degree / (n * (n - 1)) : 0,
    avgDegree: n ? degree / n : 0,
    componentCount: components.length,
    largestComponent: components[0]?.length ?? 0,
  };
}

export function communityGroups(network: Adjacency, communities: Map<string, number>) {
  const groups = new Map<number, { index: number; members: string[]; pairs: number }>();
  for (const [id, index] of communities) {
    const group = groups.get(index) ?? { index, members: [], pairs: 0 };
    group.members.push(id);
    for (const other of network.get(id) ?? []) {
      if (id < other && communities.get(other) === index) group.pairs += 1;
    }
    groups.set(index, group);
  }
  return [...groups.values()].filter((group) => group.members.length > 1);
}

// 无向最短路径（BFS），返回途经成员；不可达返回 null。
export function shortestPath(edges: AgentRelationItem[], from: string, to: string): string[] | null {
  if (from === to) return [from];
  const adjacency = buildAdjacency(edges);
  const previous = new Map<string, string>();
  const queue = [from];
  const seen = new Set([from]);
  for (let head = 0; head < queue.length; head += 1) {
    const current = queue[head];
    for (const next of [...(adjacency.get(current) ?? [])].sort()) {
      if (seen.has(next)) continue;
      seen.add(next);
      previous.set(next, current);
      if (next === to) {
        const path = [to];
        let cursor = to;
        while (previous.has(cursor)) {
          cursor = previous.get(cursor) as string;
          path.unshift(cursor);
        }
        return path;
      }
      queue.push(next);
    }
  }
  return null;
}

// 路径上相邻成员之间的边（任一方向都算）。
export function pathEdgeIds(edges: AgentRelationItem[], path: string[] | null): Set<string> {
  const result = new Set<string>();
  if (!path || path.length < 2) return result;
  const pairs = new Set<string>();
  for (let index = 1; index < path.length; index += 1) pairs.add(pairKey(path[index - 1], path[index]));
  for (const edge of edges) if (pairs.has(pairKey(edge.subjectUserId, edge.objectUserId))) result.add(edge.id);
  return result;
}

// 以 center 为中心的 k 跳邻域。
export function egoNetwork(edges: AgentRelationItem[], center: string, hops: number): Set<string> {
  const adjacency = buildAdjacency(edges);
  const result = new Set([center]);
  let frontier = [center];
  for (let hop = 0; hop < hops; hop += 1) {
    const next: string[] = [];
    for (const id of frontier) {
      for (const neighbor of adjacency.get(id) ?? []) {
        if (!result.has(neighbor)) {
          result.add(neighbor);
          next.push(neighbor);
        }
      }
    }
    frontier = next;
  }
  return result;
}
