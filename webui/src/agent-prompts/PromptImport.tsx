import { Checkbox, Input, Modal, Typography } from "antd";
import { useMemo, useState } from "react";
import { parsePrivateImport } from "../private-agent/private-meta";
import { parseImport } from "./prompt-meta";
import type { Section } from "./PromptSection";

type Change = { sectionId: string; mode: string; text: string; note: string };

export function PromptImport({ rows, target, privateChat, busy, onImport, onClose }: {
  rows: Section[];
  target: string;
  privateChat?: boolean;
  busy: boolean;
  onImport: (changes: Change[], safety: boolean) => Promise<boolean>;
  onClose: () => void;
}): React.JSX.Element {
  const [text, setText] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const parsed = useMemo(() => privateChat ? parsePrivateImport(text) : { ...parseImport(text), skipped: 0 }, [privateChat, text]);
  const risks = parsed.changes.filter(({ sectionId, mode }) =>
    (mode === "disable" || mode === "replace") && rows.some((item) => item.id === sectionId && item.safety));
  const update = (value: string) => { setText(value); setConfirmed(false); };
  return <Modal open title="导入提示词覆盖" okText="导入" cancelText="取消" confirmLoading={busy}
    okButtonProps={{ disabled: !!parsed.error || (!!risks.length && !confirmed) }}
    onOk={async () => { if (await onImport(parsed.changes, !!risks.length)) onClose(); }}
    onCancel={() => { if (!busy) onClose(); }}>
    <p>导入到<strong>{target}</strong>，同名分段会被覆盖。可粘贴 JSON 或选择导出的文件。</p>
    <Input.TextArea value={text} onChange={(event) => update(event.target.value)} disabled={busy}
      autoSize={{ minRows: 5, maxRows: 14 }} aria-label="导入 JSON" />
    <input type="file" accept="application/json,.json" aria-label="选择导出文件" className="pst-file" disabled={busy}
      onChange={(event) => { const file = event.target.files?.[0]; if (file) void file.text().then(update); }} />
    {text && (parsed.error ? <Typography.Text type="danger">{parsed.error}</Typography.Text>
      : <p>将导入 {parsed.changes.length} 处覆盖{parsed.skipped ? `，跳过 ${parsed.skipped} 项` : ""}</p>)}
    {risks.length > 0 && <Checkbox checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}>
      我确认删除或替换 {risks.length} 个安全分段（{risks.map((item) => item.sectionId).join("、")}）
    </Checkbox>}
  </Modal>;
}
