import { Button, Empty, Tag } from "antd";
import { useState } from "react";
import { AgentSheet, useAgentPhone } from "./agent-workspace/AgentSheet";
import { Link } from "react-router-dom";
import { AUDIT_OUTCOME_META, auditOutcome, auditOutcomeLabel } from "./agent-meta";
import { formatTime } from "./shared";
import type { AgentAudit, WebAudit } from "./types";
import { platformName, scopeLink } from "./workspace";
import "./audit.css";

export function AuditTable({ rows }: { rows: Array<AgentAudit | WebAudit> }): React.JSX.Element {
  const phone = useAgentPhone();
  const [id, setId] = useState("");
  const selected = rows.find((row) => row.id === id);
  if (!rows.length) return <Empty description="没有匹配的记录" />;
  return <div className="audit-ledger">
    <table aria-label="操作明细">
      <thead><tr><th>时间</th><th>操作</th><th>对象</th><th>结果</th><th>详情</th></tr></thead>
      <tbody>{rows.map((row) => {
        const agent = "toolName" in row;
        const outcome = agent ? auditOutcome(row) : row.result === "success" ? "success" : "failed";
        return <tr key={row.id}>
          <td><time>{formatTime(row.createdAt)}</time></td>
          <td><strong>{agent ? row.toolName : row.action}</strong>
            {!agent && <small>{row.requestId}</small>}
            {!phone && agent && row.actorUserId && <Link to={scopeLink("/users?user=" + row.actorUserId, row.platform ?? "")}>成员 {row.actorUserId}</Link>}
          </td>
          <td>{agent ? <>
            {row.platform && <Tag>{platformName(row.platform)}</Tag>}
            {phone ? row.groupName || row.groupId : <Link to={scopeLink(`/agent/${row.groupId}?tab=audit`, row.platform ?? "")}>{row.groupName || row.groupId}</Link>}
          </> : <>
            {[row.resourceType, row.resourceId].filter(Boolean).join("/")}
            <small>会话 {row.actorSession}</small>
          </>}</td>
          <td><Tag color={AUDIT_OUTCOME_META[outcome].color} title={row.result}>
            {agent ? auditOutcomeLabel(row) : outcome === "success" ? "成功" : "失败"}
          </Tag></td>
          <td>
            {!phone && agent && row.traceId && <Link to={scopeLink(`/agent/${row.groupId}?tab=debug&debug.trace=${encodeURIComponent(row.traceId)}`, row.platform ?? "")}>执行记录 ↗</Link>}
            {!phone && agent && row.detail && <span>{row.detail}</span>}
            <Button type="link" onClick={() => setId(row.id)}>{phone ? "查看" : agent ? "工具参数" : "请求详情"}</Button>
          </td>
        </tr>;
      })}</tbody>
    </table>
    <AgentSheet open={!!selected} title="操作详情" onClose={() => setId("")}>
      {selected && <div className="audit-detail">
        <time>{formatTime(selected.createdAt)}</time>
        {"toolName" in selected ? <>
          <h3>{selected.toolName}</h3>
          {phone && <>
            <Link to={scopeLink(`/agent/${selected.groupId}?tab=audit`, selected.platform ?? "")} onClick={() => setId("")}>{selected.groupName || selected.groupId}</Link>
            {selected.actorUserId && <Link to={scopeLink("/users?user=" + selected.actorUserId, selected.platform ?? "")} onClick={() => setId("")}>成员 {selected.actorUserId}</Link>}
          </>}
          {selected.detail && <p>{selected.detail}</p>}
          {selected.traceId && <Link onClick={() => setId("")} to={scopeLink(`/agent/${selected.groupId}?tab=debug&debug.trace=${encodeURIComponent(selected.traceId)}`, selected.platform ?? "")}>执行记录 ↗</Link>}
          <pre>{JSON.stringify(selected.arguments, null, 2)}</pre>
        </> : <>
          <h3>{selected.action}</h3>
          <p>请求 {selected.requestId} · 会话 {selected.actorSession}</p>
          <pre>{JSON.stringify(selected.detail, null, 2)}</pre>
        </>}
      </div>}
    </AgentSheet>
  </div>;
}
