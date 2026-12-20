import { Empty, Tag } from "antd";
import { Link } from "react-router-dom";
import { AUDIT_OUTCOME_META, auditOutcome, auditOutcomeLabel } from "./agent-meta";
import { formatTime } from "./shared";
import type { AgentAudit, WebAudit } from "./types";
import { platformName, scopeLink } from "./workspace";
import "./audit.css";

export function AuditTable({ rows }: { rows: Array<AgentAudit | WebAudit> }): React.JSX.Element {
  if (!rows.length) return <Empty description="没有匹配的记录" />;
  return <div className="audit-ledger">
    <table aria-label="操作明细">
      <thead><tr><th>时间</th><th>操作</th><th>对象</th><th>结果</th><th>详情</th></tr></thead>
      <tbody>{rows.map((row) => {
        const agent = "toolName" in row;
        const outcome = agent ? auditOutcome(row) : row.result === "success" ? "success" : "failed";
        const info = agent ? row.arguments : row.detail;
        return <tr key={row.id}>
          <td><time>{formatTime(row.createdAt)}</time></td>
          <td><strong>{agent ? row.toolName : row.action}</strong>
            {!agent && <small>{row.requestId}</small>}
            {agent && row.actorUserId && <Link to={scopeLink("/users?user=" + row.actorUserId, row.platform ?? "")}>成员 {row.actorUserId}</Link>}
          </td>
          <td>{agent ? <>
            {row.platform && <Tag>{platformName(row.platform)}</Tag>}
            <Link to={scopeLink(`/agent/${row.groupId}?tab=audit`, row.platform ?? "")}>{row.groupName || row.groupId}</Link>
          </> : <>
            {[row.resourceType, row.resourceId].filter(Boolean).join("/")}
            <small>会话 {row.actorSession}</small>
          </>}</td>
          <td><Tag color={AUDIT_OUTCOME_META[outcome].color} title={row.result}>
            {agent ? auditOutcomeLabel(row) : outcome === "success" ? "成功" : "失败"}
          </Tag></td>
          <td>
            {agent && row.traceId && <Link to={scopeLink(`/agent/${row.groupId}?tab=debug&debug.trace=${encodeURIComponent(row.traceId)}`, row.platform ?? "")}>执行记录 ↗</Link>}
            {agent && row.detail && <span>{row.detail}</span>}
            {info && Object.keys(info).length > 0 && <details>
              <summary>{agent ? "工具参数" : "请求详情"}</summary>
              <pre>{JSON.stringify(info, null, 2)}</pre>
            </details>}
            {agent && !row.traceId && !row.detail && !Object.keys(info ?? {}).length && <small>—</small>}
          </td>
        </tr>;
      })}</tbody>
    </table>
  </div>;
}
