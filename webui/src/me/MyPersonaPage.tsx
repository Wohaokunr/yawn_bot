import { LockOutlined, ReloadOutlined, SaveOutlined, UndoOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Card, Empty, Popconfirm, Skeleton, Space, Tag, Timeline, Typography } from "antd";
import { useMemo, useState } from "react";
import { PersonaCardForm } from "../agent-panels/PersonaEditor";
import { PrivatePersonaPicker } from "../agent-panels/PersonaLibrary";
import { AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { ApiError } from "../api";
import { PERSONA_MODE_META, personaActionLabel } from "../private-agent/private-meta";
import { DraftDiffModal, PageHeader, QueryErrorAlert, ServerDraftUpdateAlert, useApiQuery, useDraftSafeServerData, useUnsavedChanges } from "../shared";
import type { PersonaCard } from "../types";
import { meApi, type MyPersonaState, type PersonaWriteResult } from "./me-api";
import { formatQqTime, personaDiff, personaFieldKey } from "./me-meta";
import "./me.css";

const { Text, Paragraph } = Typography;

function errorText(reason: unknown): string {
  return reason instanceof Error ? reason.message : String(reason);
}

function snapshot(state: MyPersonaState) {
  return { ...state, version: JSON.stringify([state.revision, state.effectiveCard, state.canEdit, state.options.fields]) };
}

export function MyPersonaPage(): React.JSX.Element {
  const { message } = AntApp.useApp();
  const phone = useAgentPhone();
  const [page, setPage] = useState("");
  const query = useApiQuery({
    queryKey: ["me", "persona"], fetcher: () => meApi.persona(),
    invalidation: { resources: ["user_private_agent", "private_agent_persona", "agent_persona_library"] },
  });
  const [diffOpen, setDiffOpen] = useState(false);
  const [state, setState] = useState<MyPersonaState | null>(null);
  const [draft, setDraft] = useState<PersonaCard | null>(null);
  const [busy, setBusy] = useState("");

  const diff = useMemo(
    () => (state && draft ? personaDiff(state.effectiveCard, draft, state.options.fields) : null),
    [state, draft],
  );
  const dirty = !!diff && (Object.keys(diff.fields).length > 0 || diff.blocked.length > 0);

  // 有没保存的改动时，切页面会先确认
  useUnsavedChanges(dirty);
  const server = useMemo(() => query.data ? snapshot(query.data) : null, [query.data]);
  const drafts = useDraftSafeServerData(server, dirty, (value) => {
    setState(value);
    setDraft(value.effectiveCard);
  }, setState);

  const run = async (key: string, action: () => Promise<PersonaWriteResult>, done: (result: PersonaWriteResult) => string): Promise<void> => {
    setBusy(key);
    try {
      const result = await action();
      drafts.acceptServerData(snapshot(result.state));
      message.success(done(result));
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) query.reload();
      message.error(errorText(reason));
    } finally {
      setBusy("");
    }
  };

  if (query.error && !state) return <div className="me-page"><QueryErrorAlert error={query.error} onRetry={query.reload} /></div>;
  if (!state || !draft) return <div className="me-page"><Skeleton active paragraph={{ rows: 8 }} /></div>;

  const mode = PERSONA_MODE_META[state.mode];
  const editable = state.canEdit;
  const options = state.options;
  const canSpend = editable && state.editsLeftToday > 0 && !busy && !drafts.remoteUpdate;

  const library = editable && (options.library.length > 0 || options.presets.length > 0);
  const pages = [
    ...(library ? [["library", "切换人设"]] : []),
    ["current", "正在使用"], ["profile", "基本资料"], ["traits", "性格调节"], ["lists", "表达与偏好"],
    ["compiled", "生效提示词"], ["history", "修改与撤销"],
  ];
  const pane = pages.find(([key]) => page === key)?.[0] ?? pages[0][0];
  const show = (key: string) => !phone || pane === key;
  const editing = !phone || ["profile", "traits", "lists"].includes(pane);
  const remaining = editable && <Text type="secondary" className="me-hint">今天还能改 {state.editsLeftToday}/{state.selfEditDaily} 次</Text>;

  return <div className="me-page me-persona">
    <PageHeader
      title="私聊人设"
      subtitle={phone ? "只对你生效" : "只对你的私聊生效，群里照旧"}
      status={<Tag color={mode?.color}>{state.sourceLabel}</Tag>}
      onRefresh={query.reload}
      refreshing={query.refreshing}
    />
    {!editable && (
      <Alert
        className="me-banner"
        type="warning"
        showIcon
        icon={<LockOutlined />}
        title={state.blockedReason ?? "现在不能自己改"}
        description="可以查看当前人设，需要调整请联系管理员。"
      />
    )}

    {phone && <AgentViews label="我的人设操作" views={pages} value={pane} onChange={setPage} />}
    <div className="me-persona-grid">
      {(editing || (phone && pane === "library")) && <Card
        size="small"
        title={phone ? draft.name : "编辑人设"}
        className="me-persona-editor"
        extra={remaining}
      >
        {drafts.remoteUpdate && <ServerDraftUpdateAlert onKeep={drafts.keepDraft}
          onCompare={() => setDiffOpen(true)} onReload={drafts.reloadRemote} />}
        <DraftDiffModal open={diffOpen} draft={draft} server={drafts.remoteUpdate?.effectiveCard} onClose={() => setDiffOpen(false)} />
        {library && show("library") && <PrivatePersonaPicker options={options} current={state.mode === "library" ? state.templateId : null}
          disabled={!canSpend || dirty}
          onTemplate={(id) => void run("template", () => meApi.useTemplate(id, state.revision), () => "私聊会跟随这套人设")}
          onPreset={(id) => void run("preset", () => meApi.usePreset(id, state.revision), () => "已套用预设，名字保持不变")} />}
        {editable && show("library") && dirty && <p className="me-hint">保存或放弃当前改动后可切换人设。</p>}
        {editable && state.editsLeftToday === 0 && <p className="me-hint">今天的修改次数已用完，仍可撤销或回到默认。</p>}
        {editing && <PersonaCardForm value={draft} original={state.effectiveCard} onChange={setDraft} page={phone ? pane : undefined} privateChat
          canEdit={(key) => canSpend && personaFieldKey(key) in options.fields} />}
        {diff && diff.blocked.length > 0 && (
          <Alert type="info" showIcon title={`管理员没开放这些字段给你改：${diff.blocked.join("、")}，保存时会被拒绝`} />
        )}
        {editable && dirty && (
          <div className="me-actions">
            <Space wrap>
              <Button
                type="primary"
                icon={<SaveOutlined />}
                disabled={!canSpend || !dirty || (diff?.blocked.length ?? 0) > 0}
                loading={busy === "save"}
                onClick={() => diff && void run("save", () => meApi.patchPersona(diff.fields, state.revision), (result) => (result.changed.length ? `已保存：${result.changed.join("、")}` : "已保存"))}
              >保存人设</Button>
              <Button disabled={!dirty} onClick={() => drafts.remoteUpdate ? drafts.reloadRemote() : setDraft(state.effectiveCard)}>放弃改动</Button>
            </Space>
          </div>
        )}
      </Card>}

      {(!phone || ["current", "compiled", "history"].includes(pane)) && <div className="me-persona-side">
        {(show("current") || show("compiled")) && <Card size="small" title={state.effectiveCard.name}>
          {show("current") && <>
            <Paragraph className="me-summary">{state.summary}</Paragraph>
            <Text type="secondary" className="me-hint">
              {mode?.hint}
              {state.callThem && <> · 称呼你“{state.callThem}”{state.callThemSource === "chat_prefs" ? "（来自聊天偏好）" : ""}</>}
            </Text>
          </>}
          {show("compiled") && <div className="me-compiled">
            <span>当前提示词 · 约 {state.promptTokens}/{state.promptTokenLimit} tokens</span>
            <pre>{state.compiled}</pre>
          </div>}
        </Card>}
        {show("history") && <Card size="small" title="最近的修改">
          {editable && <Space wrap className="me-undo">
            <Button icon={<UndoOutlined />} disabled={!!busy || dirty || state.history.length === 0} loading={busy === "undo"} onClick={() => void run("undo", () => meApi.undoPersona(state.revision), () => "已撤销上一次修改")}>撤销上一次</Button>
            <Popconfirm title="回到默认人设？" description="当前的设置会留在历史里，可以撤销。" onConfirm={() => run("reset", () => meApi.resetPersona(state.revision), () => "已回到默认人设")}>
              <Button icon={<ReloadOutlined />} loading={busy === "reset"} disabled={!!busy || dirty || state.mode === "follow"}>回到默认</Button>
            </Popconfirm>
          </Space>}
          {dirty && <p className="me-hint">保存或放弃草稿后可撤销。</p>}
          {state.history.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没改过" /> : (
            <Timeline
              items={state.history.slice(0, 8).map((item) => ({
                children: <div className="me-history">
                  <Space size={6} wrap>
                    <strong>{personaActionLabel(item.action)}</strong>
                    <Tag>{item.by === "self" ? "我自己" : "管理员"}</Tag>
                    <Text type="secondary" className="me-hint">{formatQqTime(item.at)}</Text>
                  </Space>
                  {item.changed.length > 0 && <Text type="secondary" className="me-hint">改了：{item.changed.join("、")}</Text>}
                </div>,
              }))}
            />
          )}
          <Text type="secondary" className="me-hint">在私聊里对 Bot 说“以后自称本喵”这类话，也会记在这里。</Text>
        </Card>}
      </div>}
    </div>
  </div>;
}
