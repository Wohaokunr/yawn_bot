import { Button, Typography } from "antd";
import { PagedRows } from "../../agent-workspace/PagedRows";
import { agentName, agentNodeId } from "../../relation-meta";
import type { AgentRelationGraph } from "../../types";
import { relativeTime } from "../analysis/records";
import type { RelationsContext } from "../relations-context";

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
        const { contacts, place, interactionMembers: counts } = agent;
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
          {!ctx.readOnly && counts && <div className="rel-story-counts" aria-label="Bot 互动人数">
            <span>找过 Bot <strong>{counts.callers}</strong> 人</span>
            <span>Bot 联系过 <strong>{counts.recipients}</strong> 人</span>
            <span>有来回 <strong>{counts.exchanged}</strong> 人</span>
            <span>有来回且跨天互动 <strong>{counts.regular}</strong> 人</span>
            <span>近 14 天互动 <strong>{counts.recent}</strong> 人</span>
          </div>}
          <div className="rel-story-contacts">
            <Text type="secondary" className="rel-small">
              {term || ctx.filters.member ? (recent.length ? "匹配的来往" : "没有匹配的来往") : "最近来往"}
            </Text>
            {recent.map((person) => <button type="button" key={person.userId} onClick={() => ctx.openMember(person.userId)}>
              <span className="rel-ellipsis" title={person.name}>{person.name}</span> <span>{person.stageLabel}</span>
            </button>)}
          </div>
        </div>;
      })}</PagedRows>
    </section>
  );
}
