import type { AgentRelationItem } from "../../types";

function csvCell(value: unknown): string {
  const text = String(value ?? "");
  // 以公式字符开头的单元格加前导单引号，避免表格软件执行注入公式。
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return /[",\n\r]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
}

export function relationsToCsv(
  edges: AgentRelationItem[],
  nameOf: (userId: string) => string,
  includeAdminFields: boolean,
): string {
  const header = ["主体编号", "主体", "类型", "客体编号", "客体", "置信度", "备注", "最后见到"];
  if (includeAdminFields) header.push("来源", "证据数");
  const rows = edges.map((edge) => {
    const row: unknown[] = [edge.subjectUserId, nameOf(edge.subjectUserId), edge.type, edge.objectUserId, nameOf(edge.objectUserId), edge.confidence.toFixed(2), edge.note, edge.lastSeenAt ?? ""];
    if (includeAdminFields) row.push(edge.sourceKind, edge.evidenceCount);
    return row.map(csvCell).join(",");
  });
  // BOM 让 Excel 正确识别 UTF-8 中文。
  return `﻿${[header.join(","), ...rows].join("\r\n")}\r\n`;
}

export function downloadText(filename: string, content: string, mime: string): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
