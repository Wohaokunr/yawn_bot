import { Button, Space, Typography } from "antd";
import { useState } from "react";
import { PagedRows } from "../agent-workspace/PagedRows";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { agentName, agentNodeId } from "../relation-meta";
import { QueryErrorAlert, useApiQuery } from "../shared";
import type { AgentRelationGraph, MemoryItem } from "../types";
import { BondDetailDrawer } from "./BondDetailDrawer";
import { relativeTime } from "./relation-analysis";
import type { RelationsContext } from "./relations-context";

const { Text } = Typography;

export function GroupPerspective({ ctx, graph }: { ctx: RelationsContext; graph: AgentRelationGraph }) {
  const { agents = [], background } = graph;
  const term = ctx.filters.search.trim().toLowerCase();
  return (
    <section className="rel-story" aria-label="群背景与 Bot 的位置">
      {!ctx.readOnly && background && <div>
        <Text strong>群近况</Text> <Text type="secondary" className="rel-small">{relativeTime(background.updatedAt)}</Text>
        <p>{background.text}</p>
      </div>}
      {!agents.length && <Text type="secondary">还没有足够的互动记录判断 Bot 在群里的位置。</Text>}
      <PagedRows rows={agents} phoneSize={1}>{(items) => items.map((agent) => {
        const { contacts, place } = agent;
        const index = agents.indexOf(agent);
        const recent = contacts
          .filter((person) => !ctx.filters.member || person.userId === ctx.filters.member)
          .filter((person) => !term || person.name.toLowerCase().includes(term) || person.userId.includes(term))
          .sort((a, b) => (b.lastInteractionAt ?? "").localeCompare(a.lastInteractionAt ?? ""))
          .slice(0, 5);
        return <div key={agentNodeId(index)}>
          <div className="rel-story-head">
            <Text strong>{agentName(agents, index)} 在群里</Text>
            <Text type="secondary" className="rel-small">与 {contacts.length} 位成员有来往</Text>
            <Button size="small" type="link" onClick={() => ctx.focusInGraph(agentNodeId(index))}>在全图查看</Button>
          </div>
          <p>{place || "互动记录还不够多，暂时看不出固定的相处方式。"}</p>
          <div className="rel-story-contacts">
            <Text type="secondary" className="rel-small">
              {term || ctx.filters.member ? (recent.length ? "匹配的来往" : "没有匹配的来往") : "最近来往"}
            </Text>
            {recent.map((person) => <button type="button" key={person.userId} onClick={() => ctx.openMember(person.userId)}>
              {person.name} <span>{person.stageLabel}</span>
            </button>)}
          </div>
        </div>;
      })}</PagedRows>
    </section>
  );
}

function MemberPortrait({ groupId, userId }: { groupId: string; userId: string }) {
  const [, setParams] = useSearchParams();
  const portrait = useApiQuery({
    queryKey: ["relation-member-profile", groupId, userId],
    keepPreviousData: false,
    fetcher: (signal) => api<MemoryItem[]>(`/agent/groups/${groupId}/memories?subjectUserId=${userId}&portraitOnly=true&pageSize=3`, { signal })
      .then(({ data }) => data.filter((item) => item.subjectUserId === userId && ["core", "profile", "manual"].includes(item.type)).slice(0, 3)),
    invalidation: { resources: ["agent_memory", "agent_member_data", "agent_group_data"], scope: { groupId } },
  });
  return <section>
    <div className="rel-story-head">
      <Text strong>群内画像</Text>
      <Button type="link" size="small" onClick={() => setParams((current) => {
        const next = new URLSearchParams(current);
        next.set("tab", "profiles");
        next.set("profiles.userId", userId);
        return next;
      })}>查看完整画像</Button>
    </div>
    {portrait.error ? <QueryErrorAlert error={portrait.error} onRetry={portrait.reload} /> :
      portrait.data?.map((item) => <div key={item.id} className="rel-portrait-fact">{item.content}</div>)}
    {!portrait.error && portrait.data?.length === 0 && <Text type="secondary">暂无群内画像</Text>}
  </section>;
}

export function MemberPerspective({ ctx, userId }: { ctx: RelationsContext; userId: string }) {
  const [selectedBot, selectBot] = useState<string>();
  const agents = ctx.graph.data?.agents ?? [];
  const close = () => selectBot(undefined);
  return <>
    {!ctx.readOnly && <MemberPortrait groupId={ctx.groupId} userId={userId} />}
    {agents.map(({ contacts, botId }, index) => {
      const contact = contacts.find((item) => item.userId === userId);
      if (!contact) return null;
      return <section key={agentNodeId(index)}>
        <Space wrap>
          <Text strong>与 {agentName(agents, index)} 的来往</Text>
          <Text>{contact.stageLabel}</Text>
          {contact.lastInteractionAt && <Text type="secondary" className="rel-small">{relativeTime(contact.lastInteractionAt)}</Text>}
        </Space>
        {contact.label && <div>{contact.label}</div>}
        {!ctx.readOnly && botId && <Button type="link" size="small" onClick={() => selectBot(botId)}>查看相处细节与共同经历</Button>}
      </section>;
    })}
    {!ctx.readOnly && selectedBot && <BondDetailDrawer
      groupId={ctx.groupId} userId={userId} botId={selectedBot}
      readOnly={ctx.locked} onClose={close} onOpenMember={close} onChanged={ctx.graph.reload}
    />}
  </>;
}
