import { DownloadOutlined, LockOutlined, MoreOutlined, ReloadOutlined, UndoOutlined, UnlockOutlined, UploadOutlined } from "@ant-design/icons";
import {
  Alert,
  App as AntApp,
  Button,
  Dropdown,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Switch,
  Table,
  Typography,
} from "antd";
import { useMemo, useRef, useState } from "react";
import { ApiError } from "../api";
import { downloadJson } from "../agent-debug/trace-analysis";
import { cleanPersonaCard } from "../agent-meta";
import { PersonaCardForm, PersonaPreview } from "../agent-panels/PersonaEditor";
import { AgentSheet, AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { PrivatePersonaPicker } from "../agent-panels/PersonaLibrary";
import { DraftDiffModal, formatTime, QueryErrorAlert, ServerDraftUpdateAlert, useApiQuery, useDraftSafeServerData, useUnsavedChanges } from "../shared";
import type { PersonaCard } from "../types";
import { privateApi, type PersonaOptions, type PersonaPolicy, type PersonaStats, type PersonaUserRow, type PersonaUserState } from "./private-api";
import { PagedRows } from "../agent-workspace/PagedRows";
import { cleanUserId, PERSONA_MODE_META, personaActionLabel, personaByLabel } from "./private-meta";

const { Text } = Typography;

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function PolicyCard({ policy, options, usage, stats, onSaved }: {
  policy: PersonaPolicy; options: PersonaOptions; stats: PersonaStats; usage: Record<string, number>; onSaved: () => void;
}): React.JSX.Element {
  const phone = useAgentPhone();
  const [view, setView] = useState("default");
  const { message } = AntApp.useApp();
  const [draft, setDraft] = useState(policy);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const baseline = useRef(policy);
  const baseRevision = useRef(policy.revision);
  const [diffOpen, setDiffOpen] = useState(false);
  const dirty = JSON.stringify(draft) !== JSON.stringify(baseline.current);
  useUnsavedChanges(dirty);
  const server = useMemo(() => ({ ...policy, version: String(policy.revision) }), [policy]);
  const drafts = useDraftSafeServerData(server, dirty, (value) => {
    const { version, ...next } = value;
    baseline.current = next;
    baseRevision.current = Number(version);
    setDraft(next);
  }, (value) => {
    const { version, ...next } = value;
    baseline.current = next;
    baseRevision.current = Number(version);
  });
  const save = async (): Promise<void> => {
    setSaving(true);
    try {
      const saved = await privateApi.savePolicy({
        enabled: draft.enabled,
        selfEdit: draft.selfEdit,
        selfEditDaily: draft.selfEditDaily,
        selfFields: draft.selfFields,
        allowPresets: draft.allowPresets,
        allowLibrary: draft.allowLibrary,
        defaultTemplateId: draft.defaultTemplateId ?? "",
        expectedRevision: baseRevision.current,
      });
      drafts.acceptServerData({ ...saved.policy, version: String(saved.policy.revision) });
      setOpen(false);
      message.success("人设策略已保存，下一轮私聊生效");
      onSaved();
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) { message.warning("策略刚被别处改过，已刷新"); onSaved(); } else message.error(errorText(reason));
    } finally {
      setSaving(false);
    }
  };
  return <>
    <Button type="text" onClick={() => setOpen(true)}>{dirty ? "继续编辑" : phone ? "策略" : "私聊人设策略"}</Button>
    <AgentSheet title="私聊人设策略" open={open} keep onClose={() => { if (!saving) setOpen(false); }}
      extra={<Button type="primary" disabled={!dirty || Boolean(drafts.remoteUpdate)} loading={saving} onClick={() => void save()}>保存策略</Button>}>
      {phone && <AgentViews label="私聊人设策略" value={view} onChange={setView}
        views={[["default", "默认人设"], ["access", "修改权限"]]} />}
      {drafts.remoteUpdate && <ServerDraftUpdateAlert onKeep={drafts.keepDraft} onCompare={() => setDiffOpen(true)} onReload={drafts.reloadRemote} />}
      <DraftDiffModal open={diffOpen} draft={draft} server={drafts.remoteUpdate} onClose={() => setDiffOpen(false)} />
      <div className="pa-policy">
        {(!phone || view === "default") && <>
          <label className="pa-switch"><Switch checked={draft.enabled} onChange={(enabled) => setDraft({ ...draft, enabled })} aria-label="启用每用户人设" /><span><strong>启用每用户人设</strong><small>关掉后所有人暂时都用私聊默认，已有设置保留</small></span></label>
          <div className="pa-field"><Text strong>私聊默认人设</Text><Select
            showSearch={{ optionFilterProp: "label" }}
            allowClear
            placeholder="跟随群聊全局人设"
            value={draft.defaultTemplateId ?? undefined}
            onChange={(value?: string) => setDraft({ ...draft, defaultTemplateId: value ?? null })}
            options={options.library.map((item) => ({ value: item.id, label: item.name + (usage[item.id] ? " · " + usage[item.id] + " 人跟随" : ""), title: item.summary }))}
            aria-label="私聊默认人设"
          /></div>
          <div className="pa-persona-counts pa-field-wide">
            <span>专属 {stats.custom} 人</span><span>跟随模板 {stats.library} 人</span>
            <span>跟随默认 {stats.follow} 人</span><span>锁定 {stats.locked} 人</span>
            <span>今天自行修改 {stats.selfEditsToday} 次</span>
          </div>
          {policy.updatedAt && <Text type="secondary" className="pa-field-wide">第 {policy.revision} 版 · {formatTime(policy.updatedAt)}</Text>}
        </>}
        {(!phone || view === "access") && <>
          <label className="pa-switch"><Switch checked={draft.selfEdit} onChange={(selfEdit) => setDraft({ ...draft, selfEdit })} aria-label="允许本人在私聊里改" /><span><strong>允许本人在私聊里改</strong><small>本人可以在聊天或个人设置里调整人设</small></span></label>
          <label className="pa-switch"><Switch checked={draft.allowPresets} onChange={(allowPresets) => setDraft({ ...draft, allowPresets })} aria-label="允许本人套用预设" /><span><strong>允许本人套用预设</strong><small>套用后保留名字，之后可以独立调整</small></span></label>
          <label className="pa-switch"><Switch checked={draft.allowLibrary} onChange={(allowLibrary) => setDraft({ ...draft, allowLibrary })} aria-label="允许本人选人设库模板" /><span><strong>允许本人选人设库模板</strong><small>只能选择已保存到人设库的模板</small></span></label>
          <div className="pa-field"><Text strong>每日基础额度</Text><InputNumber min={0} max={100} value={draft.selfEditDaily} onChange={(value) => setDraft({ ...draft, selfEditDaily: Number(value ?? 0) })} suffix="次" aria-label="每天最多改几次" /></div>
          <div className="pa-field pa-field-wide"><Text strong>本人能改的字段</Text><Select
            mode="multiple"
            value={draft.selfFields}
            onChange={(selfFields: string[]) => setDraft({ ...draft, selfFields })}
            options={Object.entries(options.fields).map(([value, label]) => ({ value, label }))}
            aria-label="本人能改的字段"
            maxTagCount="responsive"
          /></div>
        </>}
      </div>
    </AgentSheet>
  </>;
}

function UserDrawer({ userId, options, onClose, onChanged }: { userId: string; options: PersonaOptions; onClose: () => void; onChanged: () => void }): React.JSX.Element {
  const { message, modal } = AntApp.useApp();
  const query = useApiQuery<PersonaUserState>({
    queryKey: ["private-persona-user", userId],
    fetcher: (signal) => privateApi.personaUser(userId, signal),
    invalidation: { resources: ["private_agent_persona", "agent_persona_library"] },
  });
  const [card, setCard] = useState<PersonaCard | null>(null);
  const hasLibrary = !!(options.presets.length || options.library.length);
  const [pane, setPane] = useState(hasLibrary ? "library" : "current");
  const editing = ["profile", "lists", "traits"].includes(pane);
  const [busy, setBusy] = useState(false);
  const [saveAsOpen, setSaveAsOpen] = useState(false);
  const [templateName, setTemplateName] = useState("");
  const [switchUser, setSwitchUser] = useState(true);
  const [groupId, setGroupId] = useState("");
  const [importText, setImportText] = useState("");
  const state = query.data;
  const baseline = useRef<PersonaCard | null>(null);
  const baseRevision = useRef(0);
  const [diffOpen, setDiffOpen] = useState(false);
  const dirty = Boolean(card && JSON.stringify(card) !== JSON.stringify(baseline.current));
  useUnsavedChanges(dirty);
  // 跟随模板时，模板更新不会递增用户自己的修订号。
  const snapshot = (value: PersonaUserState) => ({
    ...value,
    card: value.mode === "custom" ? value.card : value.effectiveCard,
    version: JSON.stringify([value.revision, value.effectiveCard]),
  });
  const server = useMemo(() => state ? snapshot(state) : null, [state]);
  const drafts = useDraftSafeServerData(server, dirty, (value) => {
    baseline.current = value.card;
    baseRevision.current = value.revision;
    setCard(value.card);
  }, (value) => {
    baseline.current = value.card;
    baseRevision.current = value.revision;
  });

  const act = async (work: () => Promise<unknown>, done: string): Promise<void> => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await work() as { state?: PersonaUserState };
      if (result?.state) drafts.acceptServerData(snapshot(result.state));
      message.success(done);
      setSaveAsOpen(false);
      query.reload();
      onChanged();
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) { message.warning("这位用户的人设刚被改过（可能是他自己在私聊里改的），已刷新"); query.reload(); }
      else message.error(errorText(reason));
    } finally {
      setBusy(false);
    }
  };

  const close = () => {
    if (busy) return;
    if (!dirty) return onClose();
    modal.confirm({ title: "放弃这份私聊人设草稿？", okText: "放弃", cancelText: "继续编辑", onOk: onClose });
  };

  return <AgentSheet open className="pa-user-drawer" width={820} onClose={close}
    title={`私聊人设 · ${userId}`}
    extra={state && card && (editing || dirty) && <Button type="primary" loading={busy} disabled={Boolean(drafts.remoteUpdate) || (!dirty && state.mode === "custom")}
      onClick={() => void act(() => privateApi.setCard(userId, cleanPersonaCard(card), baseRevision.current), "已保存为专属人设，下一轮生效")}>保存</Button>}>
    {query.error && !state ? <QueryErrorAlert error={query.error} onRetry={query.reload} /> : !state || !card ? <Skeleton active /> : <>
      <AgentViews label="用户人设操作" value={pane} onChange={setPane} views={[
        ...(hasLibrary ? [["library", "切换人设"]] : []), ["profile", "基本资料"], ["traits", "性格调节"],
        ["lists", "表达与偏好"], ["preview", "提示词预览"], ["current", "当前设置与权限"],
        ["manage", "复制与管理"], ["history", "修改历史"],
      ]} />
      <div className="pa-user-detail">
      {drafts.remoteUpdate && <ServerDraftUpdateAlert onKeep={drafts.keepDraft} onCompare={() => setDiffOpen(true)} onReload={drafts.reloadRemote} />}
      <DraftDiffModal open={diffOpen} draft={card} server={drafts.remoteUpdate?.card} onClose={() => setDiffOpen(false)} />
      {(pane === "current" || pane === "library") && <div className="pa-active-persona">
        <strong>{state.effectiveCard.name}</strong> · {state.sourceLabel}{state.locked && " · 锁定"}
      </div>}
      {pane === "current" && <div>
        <p>{state.summary}</p>
        <p>称呼 {state.callThem || "未指定"}{state.callThemSource === "chat_prefs" && "（他在聊天偏好里设的）"}</p>
        <p>今天本人已改 {state.selfEditsToday} / {state.selfEditDaily} 次</p>
        {state.updatedAt && <p>最近修改 {formatTime(state.updatedAt)} · {personaByLabel(state.updatedBy)}</p>}
        <label className="pa-switch">
          <Switch checked={state.locked} disabled={dirty} loading={busy} checkedChildren={<LockOutlined />} unCheckedChildren={<UnlockOutlined />}
            onChange={(locked) => void act(() => privateApi.lock(userId, locked, state.revision), locked ? "已锁定，本人无法再修改" : "已解锁")}
            aria-label="锁定人设" />锁定后仅管理员可修改
        </label>
      </div>}
      {state.missingTemplate && <Alert type="warning" showIcon title="他选的人设库模板已被删除，现在回退到私聊默认" />}
      {state.suspended && <Alert type="info" showIcon title="每用户人设总开关已关闭，他的设置暂不生效" />}
      {dirty && <div className="pst-section-head">
        <strong>保存或撤销后可切换人设</strong>
        <Button disabled={busy} onClick={() => { if (server) drafts.acceptServerData(server); }}>撤销编辑</Button>
      </div>}
      {pane === "library" && <PrivatePersonaPicker options={options} current={state.mode === "library" ? state.templateId : null}
        disabled={busy || dirty}
        onTemplate={(id) => void act(() => privateApi.useTemplate(userId, id, state.revision), "私聊会跟随这套模板")}
        onPreset={(id) => void act(() => privateApi.usePreset(userId, id, state.revision), "已套用预设")} />}
      {editing && <>
        {state.mode !== "custom" && <p>保存后独立使用，不再跟随模板。</p>}
        <PersonaCardForm page={pane} value={card} original={baseline.current ?? undefined} onChange={setCard} privateChat canEdit={() => !busy} />
      </>}
      {pane === "preview" && <PersonaPreview card={card} privateChat />}
      {pane === "manage" && <>
      <Space wrap>
        <Space.Compact>
          <Input value={groupId} onChange={(event) => setGroupId(event.target.value.trim())} placeholder="群号" inputMode="numeric" aria-label="复制群聊人设的群号" style={{ width: 120 }} />
          <Button disabled={busy || dirty || !/^\d+$/.test(groupId)} onClick={() => void act(() => privateApi.copyGroup(userId, groupId, state.revision), "已复制群聊人设")}>复制该群人设</Button>
        </Space.Compact>
      </Space>
      <Space wrap>
        <Button icon={<UndoOutlined />} disabled={busy || dirty || state.history.length === 0} onClick={() => void act(() => privateApi.undo(userId, state.revision), "已撤销上一次修改")}>撤销上一次</Button>
        <Popconfirm title="恢复跟随默认？" description="他的专属卡会留在历史里，可以撤销。" onConfirm={() => act(() => privateApi.reset(userId, state.revision), "已恢复跟随默认")}>
          <Button disabled={busy || dirty || state.mode === "follow"}>恢复跟随默认</Button>
        </Popconfirm>
        <Button disabled={busy || dirty} onClick={() => { setTemplateName(state.effectiveCard.name); setSaveAsOpen(true); }}>存进人设库</Button>
        <Button icon={<DownloadOutlined />} onClick={() => void privateApi.exportPersona(userId).then((value) => downloadJson(`yawnbot-private-persona-${userId}.json`, value), (reason: unknown) => message.error(errorText(reason)))}>导出</Button>
        <Popconfirm title="彻底删除他的私聊人设？" description="包括修改历史，不能撤销。" okButtonProps={{ danger: true }} onConfirm={() => act(() => privateApi.clear(userId, state.revision), "已删除")}>
          <Button disabled={busy || dirty} danger>彻底删除</Button>
        </Popconfirm>
      </Space>
        <p>导入私聊人设</p>
        <Input.TextArea value={importText} onChange={(event) => setImportText(event.target.value)} placeholder="粘贴导出的 yawnbot.private-persona JSON" autoSize={{ minRows: 2, maxRows: 8 }} aria-label="导入人设 JSON" />
        <Button icon={<UploadOutlined />} style={{ marginTop: 8 }} disabled={busy || dirty || !importText.trim()} onClick={() => {
          let payload: Record<string, unknown>;
          try { payload = JSON.parse(importText) as Record<string, unknown>; } catch { message.error("不是合法的 JSON"); return; }
          void act(() => privateApi.importPersona(userId, payload, state.revision), "已导入");
        }}>导入为专属人设</Button>
      </>}
      {pane === "history" && <>
        {state.history.length === 0 ? <Text type="secondary">还没有改过</Text> : <PagedRows rows={state.history}>{(rows) => <ol className="pst-history">
          {rows.map((item, index) => <li key={`${item.at}-${index}`}>
            <Text>{formatTime(item.at)} · {personaByLabel(item.by)} · {personaActionLabel(item.action)}</Text>
            {item.changed.length > 0 && <Text type="secondary">：改了 {item.changed.join("、")}</Text>}
            {item.before.summary && <div><Text type="secondary" className="dbg-small">改之前：{item.before.templateName ? `模板「${item.before.templateName}」 ` : ""}{item.before.summary}</Text></div>}
          </li>)}
        </ol>}</PagedRows>}
      </>}
      </div>
    </>}
    <Modal open={saveAsOpen} title="把他现在的人设存进人设库" okText="保存" okButtonProps={{ disabled: !templateName.trim() }} cancelText="取消" confirmLoading={busy} onCancel={() => setSaveAsOpen(false)} onOk={() => void act(() => privateApi.saveAsTemplate(userId, templateName.trim(), switchUser, state!.revision), "已存进人设库")}>
      <Space orientation="vertical" style={{ width: "100%" }}>
        <Input value={templateName} onChange={(event) => setTemplateName(event.target.value)} maxLength={32} placeholder="模板名" aria-label="模板名" />
        <label className="pa-switch"><Switch checked={switchUser} onChange={setSwitchUser} /><span>同时让他改为跟随这张模板</span></label>
      </Space>
    </Modal>
  </AgentSheet>;
}

export function PersonaTab({ userId, onPickUser }: { userId: string; onPickUser: (userId: string | null) => void }): React.JSX.Element {
  const { message } = AntApp.useApp();
  const phone = useAgentPhone();
  const [q, setQ] = useState("");
  const [source, setSource] = useState("");
  const [selected, setSelected] = useState<string[] | null>(null);
  const [batching, setBatching] = useState(false);
  const query = useApiQuery({
    queryKey: ["private-persona-users", q, source],
    fetcher: (signal) => privateApi.personaUsers({ q, source }, signal),
    invalidation: { resources: ["private_agent_persona", "agent_persona_library"] },
  });
  const data = query.data;

  const batch = async (action: "reset" | "lock" | "unlock" | "clear"): Promise<void> => {
    if (!selected?.length || batching) return;
    setBatching(true);
    try {
      const result = await privateApi.batch(selected, action);
      message.success(`已处理 ${result.done.length} 位${result.failed.length ? `，${result.failed.length} 位失败` : ""}`);
      setSelected(null);
      query.reload();
    } catch (reason) {
      message.error(errorText(reason));
    } finally {
      setBatching(false);
    }
  };

  if (query.error && !data) return <QueryErrorAlert error={query.error} onRetry={query.reload} />;
  if (!data) return <Skeleton active paragraph={{ rows: 8 }} />;
  const openId = cleanUserId(q);

  return <div className="pa-persona">
    <div className="persona-heading">
      <h3>用户人设</h3>
      <PolicyCard stats={data.stats} usage={data.templateUsage} policy={data.policy} options={data.options} onSaved={query.reload} />
      {phone && !selected ? (
        <Dropdown trigger={["click"]} menu={{ items: [
          { key: "batch", label: "批量管理" }, { key: "refresh", label: "刷新人设列表" },
        ], onClick: ({ key }) => key === "batch" ? setSelected([]) : query.reload() }}>
          <Button type="text" icon={<MoreOutlined />} loading={query.refreshing} aria-label="更多人设操作" />
        </Dropdown>
      ) : <Button type="text" disabled={batching} onClick={() => setSelected(selected ? null : [])}>
        {selected ? "退出批量" : "批量管理"}
      </Button>}
      {!phone && <Button type="text" icon={<ReloadOutlined />} onClick={query.reload} loading={query.refreshing} aria-label="刷新人设列表" />}
    </div>
    {!data.policy.enabled && <Alert type="info" title="个人设置已暂停，所有人暂用私聊默认人设" />}
    {data.stats.missingTemplate > 0 && <Alert type="warning" title={`${data.stats.missingTemplate} 位用户的模板已删除，当前使用默认人设`} />}
    <div className="pa-persona-users">
      <div className="pa-persona-search">
        <Input.Search allowClear placeholder={phone ? "搜用户" : "QQ 或名称"} onSearch={(value) => { setQ(value.trim()); setSelected(null); }}
          disabled={batching} aria-label="搜索用户" enterKeyHint="search" />
        <Select value={source} onChange={(value) => { setSource(value); setSelected(null); }} disabled={batching}
          aria-label="按来源筛选" options={[{ value: "", label: "全部" }, { value: "custom", label: "专属" },
            { value: "library", label: "跟随模板" }, { value: "follow", label: "跟随默认" }]} />
      </div>
      {openId && !query.refreshing && !data.users.some((row) => row.userId === openId) &&
        <Button onClick={() => onPickUser(openId)}>为 {openId} 设置私聊人设</Button>}
      {!!selected?.length && <Space wrap>
        <Text>已选 {selected.length} 位</Text>
        <Popconfirm title="让所选用户恢复跟随默认人设？" onConfirm={() => batch("reset")}>
          <Button disabled={batching}>跟随默认</Button>
        </Popconfirm>
        <Button disabled={batching} onClick={() => void batch("lock")}>锁定</Button>
        <Button disabled={batching} onClick={() => void batch("unlock")}>解锁</Button>
        <Popconfirm title={`彻底删除 ${selected.length} 位用户的私聊人设和历史？`} okButtonProps={{ danger: true }} onConfirm={() => batch("clear")}>
          <Button danger disabled={batching}>彻底删除</Button>
        </Popconfirm>
      </Space>}
      <Table<PersonaUserRow> tableLayout="fixed" size="small" rowKey="userId" dataSource={data.users} showHeader={!!selected}
        pagination={{ pageSize: phone ? 5 : 20, hideOnSinglePage: true, simple: true }}
        rowSelection={selected ? {
          selectedRowKeys: selected, onChange: (keys) => setSelected(keys.map(String)),
          getCheckboxProps: (row) => ({ "aria-label": `选择 ${row.userId}`, disabled: batching }),
        } : undefined}
        locale={{ emptyText: q || source ? "没有匹配的用户" : "输入 QQ 号搜索，就能为新用户设置人设" }}
        columns={[{ title: "用户人设", render: (_, row) => <button type="button" className="pa-user-row"
          disabled={batching} onClick={() => {
            if (!selected) return onPickUser(row.userId);
            setSelected(selected.includes(row.userId) ? selected.filter((id) => id !== row.userId) : [...selected, row.userId]);
          }}>
          <span><strong>{row.name}</strong>{row.userId}</span>
          <span>{row.templateName ? `跟随「${row.templateName}」` : PERSONA_MODE_META[row.mode].label}
            {row.locked && <LockOutlined aria-label="锁定" />}{row.missingTemplate && " · 模板已删"}</span>
          <span className="pa-row-summary">{row.summary}</span>
          <span>{[row.selfEditsToday ? `今天改 ${row.selfEditsToday} 次` : "", row.updatedAt && formatTime(row.updatedAt),
            row.updatedBy && personaByLabel(row.updatedBy)].filter(Boolean).join(" · ")}</span>
        </button> }]}
      />
    </div>
    {userId && <UserDrawer key={userId} userId={userId} options={data.options} onClose={() => onPickUser(null)} onChanged={query.reload} />}
  </div>;
}
