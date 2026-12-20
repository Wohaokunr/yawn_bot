import { Tabs } from "antd";
import { useSearchParams } from "react-router-dom";
import { AgentAuditsPanel } from "./agent-panels/AgentAuditsPanel";
import { PageHeader } from "./shared";

export function WebAuditsPage(): React.JSX.Element {
  const [params, setParams] = useSearchParams();
  return <>
    <PageHeader title="操作审计" subtitle="查看 WebUI 操作记录和群 Agent 工具调用" />
    <Tabs activeKey={params.get("tab") === "agent" ? "agent" : "web"} onChange={(key) => {
      const next = new URLSearchParams(params);
      if (key === "web") next.delete("tab"); else next.set("tab", key);
      setParams(next, { replace: true });
    }} items={[
      { key: "web", label: "WebUI 操作记录", children: <AgentAuditsPanel web /> },
      { key: "agent", label: "群 Agent 审计", children: <AgentAuditsPanel /> },
    ]} />
  </>;
}
