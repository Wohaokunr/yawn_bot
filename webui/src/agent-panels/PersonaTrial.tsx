import { Button, Checkbox, Input, Select } from "antd";
import { useState } from "react";
import { TraceCompareView } from "../agent-debug/ResultDiff";
import { PERSONA_TRIAL_SCENARIOS as scenarios } from "../agent-meta";
import { EditableSnapshot } from "../agent-prompts/PromptSectionEditor";
import { api } from "../api";
import { QueryErrorAlert } from "../shared";
import type { AgentDebugResponse, PersonaCard } from "../types";

export function PersonaTrial({ groupId, card }: { groupId: string; card: PersonaCard }): React.JSX.Element {
  const [actor, setActor] = useState("");
  const [scenario, setScenario] = useState("ordinary");
  const [custom, setCustom] = useState("");
  const [runModel, setRunModel] = useState(false);
  const [running, setRunning] = useState(false);
  const [baseline, setBaseline] = useState<AgentDebugResponse>();
  const [attempt, setAttempt] = useState<{ input: string; result?: AgentDebugResponse; error?: string }>();
  const scene = scenarios.find((item) => item.value === scenario)!;
  const text = (scene.value === "custom" ? custom : scene.text).trim();
  const input = JSON.stringify({ mode: scene.mode, actorUserId: Number(actor), text, runModel, personaDraft: card });
  const current = attempt?.input === input ? attempt : undefined;
  const result = current?.result;
  const valid = /^[1-9]\d*$/.test(actor) && Number.isSafeInteger(Number(actor)) && !!text;
  const run = async () => {
    setRunning(true);
    setAttempt(undefined);
    try {
      const { data } = await api<AgentDebugResponse>(`/agent/groups/${groupId}/debug/run`, { method: "POST", body: input });
      setAttempt({ input, result: data });
    } catch (error) {
      setAttempt({ input, error: (error as Error).message });
    } finally {
      setRunning(false);
    }
  };
  return <div className="persona-trial">
    {baseline && <p>基准人设 · {baseline.persona.appliedCard.name}</p>}
    <p>默认只预览请求。勾选调用模型后可看回答，不发到群里，不执行工具，不写入记忆。</p>
    <div className="persona-trial-input">
      <label>试演成员 QQ 号<Input value={actor} inputMode="numeric" placeholder="本群成员" onChange={(event) => setActor(event.target.value.trim())} /></label>
      <label>场景<Select aria-label="场景" value={scenario} onChange={setScenario} options={scenarios.map(({ value, label }) => ({ value, label }))} /></label>
    </div>
    {scene.value === "custom" ? <Input.TextArea value={custom} onChange={(event) => setCustom(event.target.value)}
      aria-label="试演消息" maxLength={4000} autoSize={{ minRows: 2, maxRows: 6 }} /> : <p>{text}</p>}
    <div className="persona-actions">
      <Checkbox checked={runModel} onChange={(event) => setRunModel(event.target.checked)}>调用真实模型</Checkbox>
      <Button loading={running} disabled={!valid} onClick={() => void run()}>{runModel ? "试演草稿" : "生成请求快照"}</Button>
      {baseline && <Button onClick={() => setBaseline(undefined)}>清除基准</Button>}
    </div>
    {current?.error && <QueryErrorAlert error={current.error} onRetry={run} />}
    {result && <>
      <p>{result.persona.appliedCard.name} · {result.persona.appliedEmotion.displayLabel} · {result.promptMessages.length} 条消息</p>
      {runModel && <blockquote>{result.result?.text || "模型未返回文字"}</blockquote>}
      {!baseline && <Button onClick={() => setBaseline(result)}>固定当前为基准</Button>}
      {baseline && baseline !== result && <TraceCompareView baseline={baseline} current={result} />}
      <EditableSnapshot owner={{ groupId, simulation: true }} snapshots={result.promptSnapshots ?? []} filenamePrefix="persona" />
    </>}
  </div>;
}
