import { Alert, Input, Typography } from "antd";
import { useEffect, useState } from "react";
import {
  cleanPersonaCard, PERSONA_LIMITS as limits, PERSONA_TRAIT_META, personaTraitLabel,
} from "../agent-meta";
import { api } from "../api";
import { useAgentPhone } from "../agent-workspace/AgentSheet";
import { PagedRows } from "../agent-workspace/PagedRows";
import type { PersonaCard, PersonaPreviewResult } from "../types";
import { PersonaMixer, traits } from "./PersonaMixer";
import "./persona.css";

const names = [
  ["name", "名字", limits.name], ["selfName", "自称", limits.alias], ["userTitle", "称呼", limits.alias],
] as const;
const texts = [
  ["identity", "身份", limits.identity], ["personality", "性格", limits.longText], ["speakingStyle", "说话方式", limits.longText],
] as const;
const lists = [
  ["catchphrases", "口癖", limits.catchphrases, limits.catchphraseLength],
  ["likes", "喜欢的话题", limits.topics, limits.topicLength], ["avoidTopics", "避开的话题", limits.topics, limits.topicLength],
  ["examples", "示例台词", limits.examples, limits.exampleLength],
] as const;

interface EditorProps {
  original?: PersonaCard;
  value: PersonaCard;
  onChange: (value: PersonaCard) => void;
  canEdit?: (field: keyof PersonaCard) => boolean;
  privateChat?: boolean;
  page?: string;
  baseline?: PersonaCard;
}

export function PersonaCardForm({ value, onChange, canEdit = () => true, privateChat, original, page, baseline }: EditorProps): React.JSX.Element {
  const set = <K extends keyof PersonaCard>(field: K, next: PersonaCard[K]) => onChange({ ...value, [field]: next });
  return <div className="persona-editor">
    {(page === "traits" || (!page && privateChat)) &&
      <PersonaMixer value={value} onChange={onChange} baseline={baseline} canEdit={canEdit} original={original} />}
    {(!page || page === "profile") && <>
    <div className="persona-names">
      {names.map(([key, label, length]) => <label key={key}>
        {label}
        <Input aria-label={label} disabled={!canEdit(key)} value={value[key]} maxLength={length}
          placeholder={key === "name" ? "Yawn" : key === "selfName" ? "我" : privateChat ? "对方的称呼" : "群友的称呼"}
          onChange={(event) => set(key, event.target.value)} />
      </label>)}
    </div>
    {texts.map(([key, label, length]) => <label key={key}>
      {label}
      <Input.TextArea aria-label={label} disabled={!canEdit(key)} value={value[key]} maxLength={length}
        autoSize={{ minRows: key === "identity" ? 1 : 2, maxRows: 6 }} onChange={(event) => set(key, event.target.value)} />
    </label>)}
    </>}
    {(!page || page === "lists") && <div className="persona-lists">
      {lists.map(([key, label, count, length]) => <label key={key}>
        <span>{label} <small>每行一条，最多 {count} 条</small></span>
        <Input.TextArea aria-label={label} disabled={!canEdit(key)} value={value[key].join("\n")}
          autoSize={{ minRows: 2, maxRows: 8 }}
          placeholder={key === "examples" ? "保留整句标点，示例只用于参考语气" : undefined}
          onChange={(event) => set(key, event.target.value.split("\n").slice(0, count).map((line) => Array.from(line).slice(0, length).join("")))} />
      </label>)}
    </div>}
  </div>;
}

export function PersonaDetails({ card }: { card: PersonaCard }): React.JSX.Element {
  const fields = [...texts, ...lists].map(([key, label]) => {
    const value = card[key];
    return [label, Array.isArray(value) ? value.join(key === "examples" ? "\n" : "、") : value];
  }).filter(([, value]) => value);
  return <div className="persona-details">
    {(card.selfName || card.userTitle) && <p>
      {[card.selfName && `自称「${card.selfName}」`, card.userTitle && `称呼对方「${card.userTitle}」`].filter(Boolean).join(" · ")}
    </p>}
    <PagedRows rows={fields} phoneSize={4}>{(page) => <dl className="persona-description">
      {page.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>}</PagedRows>
  </div>;
}

export function PersonaComparison({ active, candidate }: { active: PersonaCard; candidate: PersonaCard }): React.JSX.Element {
  const phone = useAgentPhone();
  const display = (value: string | string[]) => (Array.isArray(value) ? value.join("、") : value) || "未设置";
  const rows = [
    ...[...names, ...texts, ...lists].map(([key, label]) => [label, display(active[key]), display(candidate[key])]),
    ...traits.map((key) => [PERSONA_TRAIT_META[key].label, personaTraitLabel(key, active[key]), personaTraitLabel(key, candidate[key])]),
  ].filter(([, before, after]) => before !== after);
  if (!rows.length) return <p>与本群当前设置相同。</p>;
  if (phone) return <div className="persona-compare">
    <PagedRows rows={rows} phoneSize={3}>{(page) => <dl aria-label="人设变更">
      {page.map(([label, before, after]) => <div key={label}>
        <dt>{label}</dt>
        <dd><span>当前</span>{before}</dd>
        <dd><span>选中</span>{after}</dd>
      </div>)}
    </dl>}</PagedRows>
  </div>;
  return <div className="persona-compare">
    <table>
      <thead><tr><th>字段</th><th>正在用</th><th>选中人设</th></tr></thead>
      <tbody>{rows.map(([label, before, after]) =>
        <tr key={label}><th scope="row">{label}</th><td>{before}</td><td>{after}</td></tr>)}</tbody>
    </table>
  </div>;
}

export function PersonaPreview({ card, saved, privateChat, visible = true }: {
  card: PersonaCard;
  saved?: Omit<PersonaPreviewResult, "unsafe">;
  visible?: boolean;
  privateChat?: boolean;
}): React.JSX.Element {
  const [preview, setPreview] = useState<{ input: string; data?: PersonaPreviewResult; error?: string }>();
  const input = JSON.stringify(privateChat ? { card: cleanPersonaCard(card) } : cleanPersonaCard(card));
  useEffect(() => {
    if (saved) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      const path = privateChat ? "/private-agent/persona/preview" : "/agent/persona-library/preview";
      api<PersonaPreviewResult>(path, { method: "POST", body: input, signal: controller.signal }).then(
        ({ data }) => { if (!controller.signal.aborted) setPreview({ input, data }); },
        (error: Error) => { if (!controller.signal.aborted) setPreview({ input, error: error.message }); },
      );
    }, 280);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [input, saved, privateChat]);
  const current = preview?.input === input ? preview : null;
  const data = saved ?? current?.data;
  return <div className="persona-preview">
    {current?.error && !saved && <Alert type="error" title={current.error} />}
    {!saved && current?.data?.unsafe && <Alert type="warning" title={current.data.unsafe} />}
    {data?.trimmed && <p role="status">篇幅超限，模型只能看到部分内容。{data.trimmedFields?.length ? `已裁剪${data.trimmedFields.join("、")}。` : ""}</p>}
    <div hidden={!visible}>
      <p>人设 Prompt · <span>{data ? `约 ${data.promptTokens} / ${data.promptTokenLimit} tokens` : current?.error ? "预览失败" : "正在编译…"}</span></p>
      {data && <Typography.Paragraph copyable={{ text: data.compiled }}><code>{data.compiled}</code></Typography.Paragraph>}
    </div>
  </div>;
}
