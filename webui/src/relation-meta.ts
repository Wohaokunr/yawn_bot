import type { AgentRelationGraph, AgentRelationGraphNode, GroupAgentPerspective } from "./types";

export const RELATION_TYPE_GRAPH_COLORS: Record<string, string> = {
  "Bot 来往": "#6f8fd0",
  好友: "#4caf7d",
  死党: "#2fa2a0",
  情侣: "#f2608d",
  伴侣: "#d94f9e",
  亲属: "#8f63d2",
  师徒: "#e8873a",
  同事: "#4b7fd1",
  同学: "#55a3d9",
  搭子: "#b98cd6",
  对立: "#e0524f",
  mentions: "#60778e",
};

const RELATION_FALLBACK_COLOR = "#9c8f96";

export function relationTypeLabel(type: string): string {
  return type === "mentions" ? "提及" : type;
}

export function relationTypeColor(type: string): string {
  return RELATION_TYPE_GRAPH_COLORS[type] ?? RELATION_FALLBACK_COLOR;
}

export function isDashedRelationType(type: string): boolean {
  return type === "mentions" || type === "Bot 来往";
}

export function nodeDisplayName(
  node: AgentRelationGraphNode | undefined,
  userId: string,
): string {
  if (!node) return userId;
  return (node.groupNickname || node.nickname || "").trim() || userId;
}

export function agentNodeId(index: number): string {
  return `agent:${index}`;
}

export function isAgentNode(id?: string | null): boolean {
  return !!id?.startsWith("agent:");
}

export function agentName(agents: GroupAgentPerspective[], index: number): string {
  const { name, botId } = agents[index];
  return agents.length > 1 ? `${name} · ${botId ?? index + 1}` : name;
}

// 只用于画图。原始成员图仍负责关系指标、治理、编辑与数据导出。
export function withAgentContacts(graph: AgentRelationGraph, groupId: string): AgentRelationGraph {
  if (!graph.agents?.length) return graph;
  const nodes = new Map(graph.nodes.map((node) => [node.userId, node]));
  const edges = [...graph.edges];
  graph.agents.forEach(({ contacts, botId }, index, agents) => {
    if (!contacts.length) return;
    const id = agentNodeId(index);
    if (botId && !nodes.get(botId)?.linked) nodes.delete(botId);
    nodes.set(id, {
      agent: agents[index], userId: id, role: "bot", nickname: agentName(agents, index), groupNickname: null,
      linked: true, degree: contacts.length,
    });
    for (const person of contacts) {
      const member = nodes.get(person.userId);
      nodes.set(person.userId, {
        userId: person.userId, role: "member", nickname: person.name, groupNickname: null,
        ...member, linked: true, degree: (member?.degree ?? 0) + 1,
      });
      edges.push({
        id: `${id}:${person.userId}`, groupId, subjectUserId: id, objectUserId: person.userId,
        type: "Bot 来往", sourceKind: "bot_contact", lastSeenAt: person.lastInteractionAt,
        note: [person.stageLabel, person.label].filter(Boolean).join(" · "),
        confidence: 0, evidenceCount: 0,
      });
    }
  });
  return { ...graph, edges, nodes: [...nodes.values()] };
}
