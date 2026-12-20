import { ApiOutlined, SafetyOutlined, SwapOutlined } from "@ant-design/icons";
import { Button, Segmented } from "antd";
import { useNavigate, useSearchParams } from "react-router-dom";
import { groupDirectoryLink } from "./directory/directory-meta";
import { confirmDiscardChanges } from "./shared";

export type GroupWorkspaceView = "agent" | "access";

// 同一个群的 Agent 工作台与成员与权限（概览、群功能、成员、覆盖一览）是同一处工作区的两个视图，用分段切换互通。
export function GroupWorkspaceSwitch({
  groupId,
  active,
  compact = false,
}: {
  compact?: boolean;
  groupId: string;
  active: GroupWorkspaceView;
}): React.JSX.Element {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const go = (path: string) => {
    if (confirmDiscardChanges()) navigate(groupDirectoryLink(path, params));
  };
  if (compact) return <div className="agent-menu-scope">
    {active === "agent"
      ? <Button onClick={() => go(`/groups/${groupId}`)} icon={<SafetyOutlined />}>成员与权限</Button>
      : <Button onClick={() => go(`/agent/${groupId}`)} icon={<ApiOutlined />}>Agent 工作台</Button>}
    <Button onClick={() => go("/groups")} icon={<SwapOutlined />}>切换群组</Button>
  </div>;
  return (
    <Segmented
      className="group-workspace-switch"
      value={active}
      onChange={(value) => {
        if (value !== active) go(value === "agent" ? `/agent/${groupId}` : `/groups/${groupId}`);
      }}
      options={[
        { value: "agent", label: "Agent 工作台", icon: <ApiOutlined /> },
        { value: "access", label: "成员与权限", icon: <SafetyOutlined /> },
      ]}
    />
  );
}
