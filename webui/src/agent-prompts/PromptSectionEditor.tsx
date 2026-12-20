import { EyeOutlined, HistoryOutlined, SafetyCertificateOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Checkbox, Empty, Input, Segmented, Space, Spin, Typography } from "antd";
import { useMemo, useRef, useState } from "react";
import { CopyButton } from "../agent-debug/debug-utils";
import { estimateTokens } from "../agent-debug/trace-analysis";
import { api, ApiError } from "../api";
import { privateApi, type PrivatePromptCatalog, type PrivateScope } from "../private-agent/private-api";
import { DraftDiffModal, formatTime, QueryErrorAlert, ServerDraftUpdateAlert, useApiQuery, useDraftSafeServerData, useUnsavedChanges } from "../shared";
import type { AgentDebugResponse, AgentMessageItem } from "../types";
import { AgentSheet, AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { clearOverride, fetchHistory, fetchPromptCatalog, saveOverride } from "./prompt-api";
import {
  baseText, draftText, inheritedText, MODE_META, modeLabel, scopedOverride, validateDraft,
  type PromptCatalog, type PromptHistoryEntry, type PromptMode, type PromptScope, type PromptSnapshot,
} from "./prompt-meta";
import { DiffView, SectionInfo, type Section } from "./PromptSection";
import { PromptSnapshotView } from "./PromptSnapshotView";

interface Draft {
  mode: PromptMode | "inherit";
  text: string;
  note: string;
  confirmSafety: boolean;
}
type Target = { scope: PromptScope; groupId: string; simulation: boolean; changeScope: (value: PromptScope) => void } | { scope: PrivateScope; userId: string };
const { Text } = Typography;

export function GroupScope({ scope, onChange }: { scope: PromptScope; onChange: (value: PromptScope) => void }): React.JSX.Element {
  return <div className="pst-scope">
    <strong>编辑范围</strong>
    <Segmented value={scope} onChange={onChange} options={[{ value: "global", label: "所有群" }, { value: "group", label: "仅本群" }]} />
  </div>;
}

type Owner = { groupId: string; simulation: boolean } | { userId: string };

/** 请求是只读的历史快照。浮层编辑当前版本，返回时保留快照、检索与滚动位置。 */
export function EditableSnapshot({ owner, ...props }: React.ComponentProps<typeof PromptSnapshotView> & { owner: Owner }): React.JSX.Element {
  const [section, setSection] = useState("");
  return <>
    <PromptSnapshotView {...props} onOpenSection={setSection} />
    {section && <LinkedSection owner={owner} id={section} onClose={() => setSection("")} />}
  </>;
}

function LinkedSection({ owner, id, onClose }: { owner: Owner; id: string; onClose: () => void }): React.JSX.Element {
  const [scope, setScope] = useState<PromptScope>("group");
  const personal = "userId" in owner;
  const query = useApiQuery<PromptCatalog | PrivatePromptCatalog>({
    queryKey: personal ? ["private-prompt-catalog", owner.userId] : ["agent-prompt-catalog", owner.groupId],
    fetcher: (signal) => personal ? privateApi.catalog(owner.userId, signal) : fetchPromptCatalog(owner.groupId, signal),
    invalidation: { resources: [personal ? "private_agent_prompts" : "agent_prompts"] },
  });
  const row = query.data?.sections.find((item) => item.id === id);
  if (!row || !query.data) return !query.data && !query.error ? <Spin fullscreen /> :
    <AgentSheet open title="当前分段" onClose={onClose}>
      {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
        : <Empty description={`当前版本找不到分段 ${id}`} />}
    </AgentSheet>;
  return <PromptSectionEditor key={scope} row={row} revision={query.data.revision} startEdit
    target={personal ? { ...owner, scope: "user" } : { ...owner, scope, changeScope: setScope }}
    onClose={onClose} onSaved={query.reload} />;
}

export function PromptSectionEditor({ row, target, revision, onClose, onSaved, startEdit }: {
  startEdit?: boolean;
  row: Section; target: Target; revision: number; onClose: () => void; onSaved: () => void;
}): React.JSX.Element {
  const { message, modal } = AntApp.useApp();
  const { scope } = target;
  const phone = useAgentPhone();
  const [view, setView] = useState((phone && !startEdit) || !row.editable ? "content" : "edit");
  const [variant, setVariant] = useState("effective");
  const [edition, setEdition] = useState(0);
  const privateChat = "userId" in target;
  const own = scopedOverride(row, scope);
  const initial = useMemo<Draft>(() => ({
    mode: own?.mode ?? "inherit", note: own?.note ?? "", confirmSafety: false,
    text: own?.text || (own?.mode === "replace" ? row.effectiveText ?? "" : ""),
  }), [own, row.effectiveText]);
  const [state, setState] = useState(initial);
  const [saving, setSaving] = useState(false);
  const [diffOpen, setDiffOpen] = useState(false);
  const [history, setHistory] = useState<PromptHistoryEntry[]>();
  const [previewUser, setPreviewUser] = useState(privateChat ? target.userId : "");
  const [previewMessage, setPreviewMessage] = useState("");
  const [preview, setPreview] = useState<{ key: string; snapshots: PromptSnapshot[] }>();
  const [previewing, setPreviewing] = useState(false);
  const previewAnchor = useRef<HTMLDivElement>(null);
  const server = useMemo(() => ({ ...initial, version: String(revision) }), [initial, revision]);
  const baseline = useRef(server);
  const { version, ...before } = baseline.current;
  const dirty = state.mode !== before.mode || state.text !== before.text || state.note !== before.note;
  useUnsavedChanges(dirty);
  const drafts = useDraftSafeServerData(server, dirty, (value) => {
    baseline.current = value;
    const { mode, text, note } = value;
    setState({ mode, text, note, confirmSafety: false });
  }, (value) => {
    baseline.current = value;
    setState((draft) => ({ ...draft, confirmSafety: false }));
  });

  const textMode = ["replace", "append", "prepend"].includes(state.mode);
  const base = baseText(row);
  const result = draftText(row, scope, state.mode, state.text);
  const error = state.mode === "inherit" ? null : validateDraft(row, state.mode, state.text, state.confirmSafety);
  const description = privateChat ? scope === "user" ? `用户 ${target.userId} 的私聊` : "所有私聊"
    : scope === "group" ? `本群（${target.groupId}）` : "所有群";
  const modes = [
    { value: "inherit", label: scope === "global" ? "默认" : "继承全局" },
    ...row.modes.filter((mode) => scope !== "global" || mode !== "builtin").map((mode) => ({ value: mode, label: MODE_META[mode].label })),
  ];
  const changeMode = (mode: Draft["mode"]) => setState({
    ...state, mode, confirmSafety: false, text: mode === "replace" && !state.text ? inheritedText(row, scope) : state.text,
  });
  const discard = (next: () => void) => {
    if (saving) return;
    if (!dirty) return next();
    modal.confirm({ title: "放弃这份提示词草稿？", okText: "放弃修改", cancelText: "继续编辑", onOk: next });
  };
  const save = async () => {
    if (error || drafts.remoteUpdate || saving) return;
    setSaving(true);
    try {
      const expectedRevision = Number(version);
      if (state.mode === "inherit") {
        if (privateChat) await privateApi.clearOverride(row.id, target.scope, target.userId, expectedRevision);
        else await clearOverride(row.id, target.scope, target.groupId, expectedRevision);
      } else {
        const body = { ...state, mode: state.mode, text: textMode ? state.text : "", expectedRevision };
        if (privateChat) await privateApi.saveOverride(row.id, { ...body, ...target });
        else await saveOverride(row.id, { ...body, scope: target.scope, groupId: target.groupId });
      }
      message.success(`已保存「${row.title}」· ${description}`);
      onSaved();
      onClose();
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) {
        message.warning("其他页面更新了提示词。请先核对版本。");
        onSaved();
      } else message.error((reason as Error).message);
    } finally {
      setSaving(false);
    }
  };
  const loadHistory = async () => {
    try {
      setEdition(0);
      setHistory(privateChat ? await privateApi.history(row.id, target.scope, target.userId)
        : await fetchHistory(row.id, target.scope, target.groupId));
    } catch (reason) {
      message.error((reason as Error).message);
    }
  };
  const previewKey = JSON.stringify([state.mode, state.text, previewUser, previewMessage, revision]);
  const runPreview = async () => {
    const draft = { [row.id]: { mode: state.mode, text: textMode ? state.text : "" } };
    setPreviewing(true);
    try {
      let snapshots: PromptSnapshot[];
      if (privateChat) {
        const snapshot = await privateApi.preview({
          userId: previewUser, message: previewMessage, ...(scope === "user" ? { userDrafts: draft } : { globalDrafts: draft }),
        });
        snapshots = [snapshot];
      } else {
        const path = `/agent/groups/${target.groupId}`;
        const latest = (await api<AgentMessageItem[]>(path + "/messages?page=1&pageSize=1")).data[0];
        if (!latest) return message.warning("本群还没有可回放的消息。");
        const mode = "tasks" in row && row.tasks.includes("agent_dialogue") ? "dialogue"
          : row.id === "proactive.followup" ? "followup" : ["proactive.warmup", "proactive.silence"].includes(row.id) ? "warmup" : "active";
        const request = { mode, messageId: Number(latest.messageId), runModel: false, promptScope: scope, promptOverrides: draft };
        const response = await api<AgentDebugResponse>(path + "/debug/run", { method: "POST", body: JSON.stringify(request) });
        snapshots = response.data.promptSnapshots ?? [];
      }
      setPreview({ key: previewKey, snapshots });
      requestAnimationFrame(() => previewAnchor.current?.scrollIntoView?.({ block: "start" }));
    } catch (reason) {
      message.error((reason as Error).message);
    } finally {
      setPreviewing(false);
    }
  };
  const canPreview = privateChat || (target.simulation && "tasks" in row && row.tasks.some((task) => ["agent_dialogue", "agent_proactive"].includes(task)));
  const views = [
    ["content", "正文"], ...(row.editable ? [["edit", "编辑"], ["history", "历史"]] : []),
    ...(canPreview ? [["preview", "回放"]] : []),
  ];
  const global = inheritedText(row, privateChat ? "user" : "group");
  const effective = row.effectiveText ?? "";
  const compared = dirty ? result : effective;
  const variants = [
    { key: "effective", label: "生效内容", text: effective },
    ...(dirty ? [{ key: "draft", label: "草稿", text: result }] : []),
    ...(global !== effective && global !== base ? [{ key: "global", label: "全局", text: global }] : []),
    ...(base !== effective || base !== compared
      ? [{ key: "base", label: row.defaultText == null ? "运行样例" : "默认", text: base },
         { key: "diff", label: dirty ? "草稿差异" : "差异", text: "" }] : []),
  ];
  const current = variants.find(({ key }) => key === variant) ?? variants[0];
  const entry = history?.[edition];
  return <AgentSheet open width={810} onClose={() => discard(onClose)} className="pst-editor"
    title={<span className="pst-drawer-title">{row.safety && <SafetyCertificateOutlined />}{row.title}</span>}
    extra={row.editable && (dirty || (!phone && view === "edit")) && <Button type="primary" loading={saving} disabled={!!error || !!drafts.remoteUpdate} onClick={() => void save()}>保存</Button>}>
    {views.length > 1 && <AgentViews views={views} value={view} label="分段视图" onChange={(next) => {
      if (next === "history" && !history) void loadHistory();
      if (next === "content") setVariant(dirty ? "draft" : "effective");
      setView(next);
    }} />}
    <div className="pst-editor-body">
      {drafts.remoteUpdate && <ServerDraftUpdateAlert onKeep={drafts.keepDraft} onCompare={() => setDiffOpen(true)} onReload={drafts.reloadRemote} />}
      <DraftDiffModal open={diffOpen} draft={state} server={drafts.remoteUpdate} onClose={() => setDiffOpen(false)} />
      {view === "content" && <>
        <SectionInfo row={row} />
        <div>
          <div className="pst-variants">
            {variants.map(({ key, label }) => <button key={key} type="button" aria-pressed={current.key === key}
              onClick={() => setVariant(key)}>{label}</button>)}
            {current.text && <CopyButton text={current.text} label="复制分段文字" />}
          </div>
          {current.key === "diff" ? <DiffView before={base} after={compared} />
            : current.text ? <pre className="pst-card-text">{current.text}</pre>
            : <p>{row.kind === "generated" && !row.sample && current.key !== "effective" ? "还没有运行样例" : "没有文字"}</p>}
        </div>
      </>}
      {view !== "content" && (!privateChat && row.editable
        ? <GroupScope scope={target.scope} onChange={(value) => discard(() => target.changeScope(value))} />
        : <div>正在{row.editable ? "编辑" : "查看"} <strong>{description}</strong>
          {scope === "global" && " · 单独设置优先"}
        </div>)}
      {view === "edit" && <>
      {scope === "global" && "groupOverride" in row && row.groupOverride &&
        <Alert type="info" title="本群有单独设置，回放仍使用本群版本。" />}
      {row.safety && <Alert showIcon type="warning" title="这是安全相关分段" description="删除或替换后模型将看不到原约束。工具权限、配额和出站校验仍然生效。" />}
      {row.protocol && <Alert type="info" showIcon title="请保留输出格式，改动后检查模型响应能否正常解析。" />}
        <div className="pst-modes">
          <Segmented block value={state.mode} onChange={(value) => changeMode(value as Draft["mode"])} options={modes} />
          <p>{state.mode === "inherit" ? (scope === "global" ? MODE_META.default.hint : "不单独设置，跟随全局")
            : state.mode === "builtin" ? "直接使用默认内容，忽略全局设置" : MODE_META[state.mode].hint}</p>
        </div>
        {textMode && <label>
          <span className="pst-section-head"><strong>{modeLabel(state.mode)}文字</strong>
            <span>{state.text.length.toLocaleString()} / 12000 字 · 约 {estimateTokens(state.text)} tokens</span></span>
          <Input.TextArea value={state.text} aria-label="分段文字" className="pst-textarea" autoSize={{ minRows: 4, maxRows: 16 }}
            maxLength={12000} onChange={(event) => setState({ ...state, text: event.target.value, confirmSafety: false })} />
        </label>}
        {state.mode !== "inherit" && <Input value={state.note} onChange={(event) => setState({ ...state, note: event.target.value })}
          placeholder="为什么这样改？（可选）" maxLength={200} aria-label="备注" />}
        {row.safety && (state.mode === "disable" || state.mode === "replace") && <Checkbox checked={state.confirmSafety}
          onChange={(event) => setState({ ...state, confirmSafety: event.target.checked })}>我了解删除或替换这条安全约束的影响</Checkbox>}
        {error && <Text type="danger">{error}</Text>}
      {phone ? <Button onClick={() => { setVariant(dirty ? "draft" : "effective"); setView("content"); }}>
        {dirty ? "查看合并后的草稿" : "查看生效正文"}
      </Button> : <div>
        <div className="pst-section-head"><strong>保存后的分段</strong>
          <span>约 {estimateTokens(result)} tokens</span>{result && <CopyButton text={result} label="复制生效文字" />}</div>
        {result ? <pre className="pst-card-text">{result}</pre> : <p>{row.kind === "generated" && !row.sample && state.mode !== "disable" ? "还没有运行样例" : "请求里不会包含这一段"}</p>}
      </div>}
      </>}
      {view === "history" && <div>
        <div className="pst-section-head"><strong>修改历史</strong>
          <Button type="text" icon={<HistoryOutlined />} onClick={() => void loadHistory()}>刷新</Button>
        </div>
        {history && (!entry ? <p>这个范围还没有改动记录</p> : <>
          <select aria-label="选择历史版本" value={edition} onChange={(event) => setEdition(Number(event.target.value))}>
            {history.map((item, i) => <option key={i} value={i}>
              第 {item.revision} 版 · {item.action === "clear" ? "恢复默认" : modeLabel(item.override?.mode)} · {formatTime(item.at)}
            </option>)}
          </select>
          {entry.by && <p>修改人 {entry.by}</p>}
          {entry.override?.note && <p>备注 · {entry.override.note}</p>}
          {entry.override?.text && <pre className="pst-card-text">{entry.override.text}</pre>}
          <Button type="link" onClick={() => discard(() => {
            setState({ mode: entry.override?.mode ?? "inherit", text: entry.override?.text ?? "",
              note: entry.override?.note ?? "", confirmSafety: false });
            setView("edit");
          })}>载入这一版</Button>
        </>)}
      </div>}
      {view === "preview" && <div className="pst-preview">
        <p>{privateChat ? "用指定用户的资料和最近私聊构建主回合请求" : "用本群最近一条消息回放"}，不调用模型。</p>
        <Space wrap>
          {privateChat && <>
            <Input disabled={scope === "user"} value={previewUser} onChange={(event) => setPreviewUser(event.target.value.trim())} inputMode="numeric" placeholder="用户 QQ" aria-label="预览用户" />
            <Input value={previewMessage} onChange={(event) => setPreviewMessage(event.target.value)} placeholder="模拟消息（可选）" aria-label="预览消息" maxLength={2000} />
          </>}
          <Button icon={<EyeOutlined />} loading={previewing} disabled={privateChat && !/^\d{5,12}$/.test(previewUser)}
            onClick={() => void runPreview()}>预览完整请求</Button>
        </Space>
        {preview?.key === previewKey && <div ref={previewAnchor}>
          <PromptSnapshotView snapshots={preview.snapshots} filenamePrefix={`preview-${row.id}`} onOpenSection={null} />
        </div>}
      </div>}
    </div>
  </AgentSheet>;
}
