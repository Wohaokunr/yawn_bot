import { BulbOutlined, FileSearchOutlined, FileTextOutlined, LinkOutlined, SmileOutlined, SwapOutlined } from "@ant-design/icons";
import { Tabs } from "antd";
import { MobileAgentMenu } from "../agent-workspace/MobileAgentMenu";
import { useOutletContext, useSearchParams } from "react-router-dom";
import { confirmDiscardChanges } from "../shared";
import { updateSearchParams } from "../sandbox/sandbox-meta";
import { BridgeTab } from "./BridgeTab";
import { CapturesTab } from "./CapturesTab";
import { MemoryLinkTab } from "./MemoryLinkTab";
import { OffersTab } from "./OffersTab";
import { PersonaTab } from "./PersonaTab";
import { PromptsTab } from "./PromptsTab";
import { cleanUserId, parsePrivateTab, type PrivateFilter, type PrivateTab } from "./private-meta";

/** 私聊 Agent：私聊提示词注册表、每用户人设、最近请求。URL 参数统一用 ``pa.*``。 */
export function PrivateAgentPage(): React.JSX.Element {
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = parsePrivateTab(searchParams.get("pa.tab"));
  const userId = cleanUserId(searchParams.get("pa.user"));
  const update = (patch: Record<string, string | null>): void => {
    setSearchParams(updateSearchParams(searchParams, patch), { replace: true });
  };
  const setTab = (next: PrivateTab): void => {
    if (confirmDiscardChanges()) update({ "pa.tab": next === "prompts" ? null : next, "pa.section": null });
  };
  const pickUser = (next: string | null): void => update({ "pa.user": next });

  const mobile = useOutletContext<HTMLElement | null>();
  const items = [
    {
      key: "prompts",
      icon: <FileTextOutlined />, label: "提示词",
      children: <PromptsTab params={{
        userId,
        group: searchParams.get("pa.group") ?? "all",
        filter: (searchParams.get("pa.filter") ?? "all") as PrivateFilter,
        query: searchParams.get("pa.q") ?? "",
        page: Number(searchParams.get("pa.page")),
        pipeline: searchParams.get("pa.pipe") ?? "",
        sectionId: searchParams.get("pa.section") ?? "",
        update,
      }} />,
    },
    { key: "persona", icon: <SmileOutlined />, label: "人设", children: <PersonaTab userId={userId} onPickUser={pickUser} /> },
    { key: "captures", icon: <FileSearchOutlined />, label: "最近请求", children: <CapturesTab userId={userId} onPickUser={pickUser} /> },
    { key: "bridge", icon: <SwapOutlined />, label: "群聊协作", children: <BridgeTab userId={userId} onPickUser={pickUser} /> },
    { key: "memory", icon: <LinkOutlined />, label: "记忆打通", children: <MemoryLinkTab userId={userId} onPickUser={pickUser} /> },
    { key: "offers", icon: <BulbOutlined />, label: "主动提议", children: <OffersTab userId={userId} onPickUser={pickUser} /> },
  ];
  return <div className="sbx-page pa-page">
    {!mobile && <h2 className="sbx-title">私聊 Agent</h2>}
    <Tabs activeKey={tab} onChange={(key) => setTab(key as PrivateTab)} destroyOnHidden items={items}
      renderTabBar={mobile ? () => <MobileAgentMenu target={mobile} title="私聊" current={items.find((item) => item.key === tab)!.label}>
        {(close) => <nav className="agent-menu-links" aria-label="私聊分区">
          {items.map((item) => <button key={item.key} type="button" aria-current={item.key === tab ? "page" : undefined}
            onClick={() => { close(); if (item.key !== tab) setTab(item.key as PrivateTab); }}>{item.icon}{item.label}</button>)}
        </nav>}
      </MobileAgentMenu> : undefined}
    />
  </div>;
}
