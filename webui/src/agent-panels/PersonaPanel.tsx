import { EditOutlined, EllipsisOutlined, PlusOutlined, SwapOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Dropdown, Input, Select, Spin } from "antd";
import { useRef, useState } from "react";
import { api, ApiError } from "../api";
import {
  cleanPersonaCard, mergePersonaPreset, personaBehaviorPreview, personaEmotionExpressionPreview,
} from "../agent-meta";
import {
  DraftDiffModal, QueryErrorAlert, ServerDraftUpdateAlert, useApiQuery, useEntityRefresh, useUnsavedChanges,
} from "../shared";
import type { Persona, PersonaCard, PersonaTemplate } from "../types";
import { PersonaCardForm, PersonaComparison, PersonaDetails, PersonaPreview } from "./PersonaEditor";
import { PersonaLibrary } from "./PersonaLibrary";
import { PersonaMixer } from "./PersonaMixer";
import { AgentSheet, AgentViews, useAgentPhone } from "../agent-workspace/AgentSheet";
import { PersonaTrial } from "./PersonaTrial";

interface Props { groupId: string; manager?: boolean; simulation?: boolean }
interface Edit {
  target: "group" | "template" | "new";
  name: string;
  card: PersonaCard;
  original: PersonaCard;
  originalName?: string;
  version: string | null;
}

const libraryPath = "/agent/persona-library";

function impact(item: PersonaTemplate): string {
  return [
    item.isGlobal && "跟随全局的群",
    item.isPrivateDefault && "使用私聊默认的用户",
    item.privateUsers && `直接跟随的 ${item.privateUsers} 位用户`,
  ].filter(Boolean).join("、");
}

// 换群时一并清掉试演结果与基准，不能给另一个群复用。
export function PersonaPanel(props: Props): React.JSX.Element {
  return <GroupPersonas key={props.groupId} {...props} />;
}

function GroupPersonas({ groupId, manager = false, simulation = true }: Props): React.JSX.Element {
  const { message, modal } = AntApp.useApp();
  const phone = useAgentPhone();
  const [reading, setReading] = useState(false);
  const inspector = useRef<HTMLDivElement>(null);
  const [pane, setTab] = useState("profile");
  const tab = !phone && ["traits", "lists"].includes(pane) ? "profile" : pane;
  const [selected, setSelected] = useState("active");
  const [edit, setEdit] = useState<Edit>();
  const [busy, setBusy] = useState(false);
  const [diffOpen, setDiffOpen] = useState(false);
  const path = `/agent/groups/${groupId}/persona`;
  const query = useApiQuery({
    queryKey: ["agent-persona", groupId],
    fetcher: (signal) => api<Persona>(path, { signal }).then((r) => r.data),
    invalidation: { resources: ["agent_persona"], scope: { groupId } },
  });
  const library = useApiQuery({
    queryKey: ["agent-persona-library"],
    fetcher: (signal) => api<PersonaTemplate[]>(libraryPath, { signal }).then((r) => r.data),
    invalidation: { resources: ["agent_persona_library"] },
  });
  useEntityRefresh(query.reload, { resources: ["agent_persona_library"] });
  const data = query.data;
  const template = library.data?.find((item) => selected === `library:${item.id}`);
  const preset = data?.presets.find((item) => selected === `preset:${item.id}`);
  const remote = edit?.target === "template" ? template : data;
  const dirty = !!edit && (edit.target === "new" || JSON.stringify(edit.card) !== JSON.stringify(edit.original)
    || (edit.target === "template" && edit.name !== edit.originalName));
  useUnsavedChanges(dirty);
  if (!data) return query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} /> : <Spin />;

  const saved = selected === "stored" && !data.enabled;
  const active = !template && !preset && !saved;
  const card = template?.card ?? (preset ? mergePersonaPreset(data.effectiveCard, preset) : saved ? data.card : data.effectiveCard);
  const title = template?.name ?? preset?.label ?? (saved ? "本群暂存" : card.name);
  const preview = edit ? cleanPersonaCard(edit.card) : card;
  const behavior = personaBehaviorPreview(preview);
  const expression = personaEmotionExpressionPreview(data.emotion, preview.expressiveness);
  const affected = template && impact(template);
  const conflict = edit && edit.target !== "new" && edit.version !== remote?.version;
  const stored = !data.enabled && JSON.stringify(data.card) !== JSON.stringify(data.effectiveCard);

  const discard = (action: () => void) => {
    if (busy) return;
    if (!dirty) return action();
    modal.confirm({ title: "放弃未保存的修改？", okText: "放弃修改", cancelText: "继续编辑", onOk: action });
  };
  const choose = (key: string) => key !== selected && discard(() => { setEdit(undefined); setSelected(key); });
  const showForm = () => {
    setTab("profile");
    setReading(false);
    if (phone) return;
    requestAnimationFrame(() => inspector.current?.scrollIntoView?.({
      block: "start", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    }));
  };
  const begin = (target: Edit["target"]) => {
    const isTemplate = target === "template";
    showForm();
    setEdit({
      target, card: preview, original: preview, originalName: template?.name, version: isTemplate ? template!.version : data.version,
      name: isTemplate ? template!.name : target === "new" ? (template ? `${title.slice(0, 27)} 副本` : preview.name) : "",
    });
  };
  const write = async (work: () => Promise<string>, done: string) => {
    if (busy) return;
    setBusy(true);
    try {
      const next = await work();
      setEdit(undefined);
      setReading(false);
      setSelected(next);
      message.success(done);
      query.reload();
      library.reload();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        message.warning(error.message);
        query.reload();
        library.reload();
      } else message.error((error as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const saveGroup = (enabled: boolean, value: PersonaCard, version = data.version) => write(async () => {
    await api(path, { method: "PUT", body: JSON.stringify({ version, enabled, card: value }) });
    return "active";
  }, enabled ? "本群人设已保存" : "本群已跟随全局，原设置已暂存");
  const apply = () => {
    if (!template) return saveGroup(true, card);
    return write(async () => {
      await api(`${path}/apply-template`, {
        method: "POST",
        body: JSON.stringify({ templateId: Number(template.id), templateVersion: template.version, version: data.version }),
      });
      return "active";
    }, `已把「${template.name}」复制到本群`);
  };
  const useHere = (commit: () => Promise<void>) => {
    if (!active && (data.enabled || stored && !saved)) {
      modal.confirm({
        title: `在本群使用「${title}」？`, content: "会替换本群原有设置。可以先将原人设存入人设库。",
        okText: "用于本群", cancelText: "取消", onOk: commit,
      });
    } else void commit();
  };
  const save = () => {
    if (!edit || conflict) return;
    if (edit.target === "group") return useHere(() => saveGroup(true, preview, edit.version));
    const update = edit.target === "template";
    const commit = () => write(async () => {
      const { data: item } = await api<PersonaTemplate>(update ? `${libraryPath}/${template!.id}` : libraryPath, {
        method: update ? "PATCH" : "POST",
        body: JSON.stringify({ name: edit.name.trim(), card: preview, version: update ? edit.version : undefined }),
      });
      return `library:${item.id}`;
    }, update ? "模板已更新" : "已存入人设库");
    if (update && affected) {
      modal.confirm({ title: `更新「${template!.name}」？`, content: `${affected}会同步更新。`, okText: "更新模板", cancelText: "取消", onOk: commit });
    } else void commit();
  };
  const changeTemplate = (item: PersonaTemplate, remove: boolean) => {
    const action = remove ? "删除" : item.isGlobal ? "取消全局" : "设为全局";
    const content = remove
      ? `${affected ? `${affected}将回到默认设置。` : ""}已复制到群里的版本会保留。删除后无法恢复。`
      : `跟随全局的群和未指定默认模板的私聊将改用${item.isGlobal ? "内置人设" : `「${item.name}」`}。`;
    modal.confirm({
      title: remove ? `删除「${item.name}」？` : `${action}？`,
      content, okText: action, cancelText: "取消", okButtonProps: { danger: remove },
      onOk: () => write(async () => {
        await api(`${libraryPath}/${item.id}`, remove
          ? { method: "DELETE", headers: { "If-Match": item.version } }
          : { method: "PATCH", body: JSON.stringify({ version: item.version, isGlobal: !item.isGlobal }) });
        return remove ? "active" : selected;
      }, `已${action}`),
    });
  };
  const reset = () => modal.confirm({
    title: "清除本群自定义人设？", content: "本群将跟随全局，暂存内容也会删除。",
    okText: "清除", cancelText: "取消", okButtonProps: { danger: true },
    onOk: () => write(async () => {
      await api(path, { method: "DELETE", headers: data.version ? { "If-Match": data.version } : {} });
      return "active";
    }, "本群已恢复默认"),
  });

  const groupDraft: Edit = { target: "group", name: "", version: data.version, card, original: card };
  const updateCard = (next: PersonaCard) => setEdit({ ...(edit ?? groupDraft), card: next });
  const create = () => discard(() => {
    showForm();
    const blank = data.presets[0]?.card ?? data.globalCard;
    setEdit({ target: "new", name: "", card: blank, original: blank, version: null });
  });
  const heading = edit?.target === "template" ? "编辑模板" : edit?.target === "new" ? "新建人设"
    : edit ? "本群草稿" : template ? "人设库模板" : preset ? "内置预设" : saved ? "本群暂存" : data.sourceLabel;
  const displayName = edit ? edit.name || preview.name : title;
  const description = edit ? (edit.target === "group" ? "只修改本群，保留原模板。" : "模板名称和角色名字可以不同。")
    : template ? [card.name, template.isGlobal && "全局人设", template.isPrivateDefault && "私聊默认",
      template.privateUsers && `${template.privateUsers} 人跟随`].filter(Boolean).join(" · ")
    : preset ? `使用时保留名字「${card.name}」` : saved ? "尚未启用" : data.presets.find((item) => item.id === card.presetId)?.label;
  const tabs = [
    ["profile", edit ? "基本资料" : "人物设定"],
    ...(phone && edit ? [["traits", "性格调节"], ["lists", "表达与偏好"]] : []),
    ["compare", "对比本群"], ["prompt", "提示词"],
    ...(!manager && simulation ? [["trial", "试演对话"]] : []),
  ];
  const more = [
    phone && active && data.enabled && { key: "follow", label: "跟随全局", onClick: () => void saveGroup(false, data.card) },
    phone && !active && { key: "adjust", label: "调整后使用", onClick: () => begin("group") },
    phone && !active && { key: "return", label: "回到本群", onClick: () => choose("active") },
    phone && !manager && template && { key: "edit", label: "编辑模板", onClick: () => begin("template") },
    !manager && (!active || phone) && { key: "copy", label: template ? "复制为新模板" : "存入人设库", onClick: () => begin("new") },
    !manager && template && { key: "global", label: template.isGlobal ? "取消全局" : "设为全局", onClick: () => changeTemplate(template, false) },
    !manager && template && { key: "delete", label: "删除模板", danger: true, onClick: () => changeTemplate(template, true) },
    ((active && data.enabled) || saved) && { key: "reset", label: "清除本群自定义", danger: true, onClick: reset },
  ].filter((item) => !!item);
  const submit = edit && <Button type="primary" loading={busy} disabled={!!conflict || (edit.target !== "group" && !edit.name.trim())}
        onClick={() => void save()}>{phone ? "保存" : edit.target === "group" ? "保存人设" : edit.target === "new" ? "存入人设库" : "更新模板"}</Button>;
  const inspectorContent = <div ref={inspector} className={phone ? "persona-pane" : "persona-inspector"}>
      {!phone && <div className="persona-tabs" role="group" aria-label="查看人设">
        {tabs.map(([key, label]) => <button type="button" key={key} aria-pressed={tab === key} onClick={() => setTab(key)}>{label}</button>)}
        <i aria-hidden="true" style={{ transform: `translateX(${100 * tabs.findIndex(([key]) => key === tab)}%)` }} />
      </div>}
      <div className="persona-body">
        {template && !edit && <p>用于本群会复制一份，之后修改模板不会改变这份副本。</p>}
        {edit && conflict && (remote ? <ServerDraftUpdateAlert
          onKeep={() => setEdit({ ...edit, version: remote.version })} onCompare={() => setDiffOpen(true)}
          onReload={() => setEdit(undefined)} /> : <Alert type="warning" title="模板已在其他页面删除，草稿仍可另存。" />)}
        {edit && <DraftDiffModal open={diffOpen} draft={{ name: edit.name, card: edit.card }}
          server={{ name: edit.target === "template" ? template?.name : "", card: remote?.card }} onClose={() => setDiffOpen(false)} />}
        {tab === "profile" && (edit ? <>
          {edit.target !== "group" && <label className="persona-template-name">人设库名称
            <Input maxLength={32} aria-label="人设库名称" placeholder="用于检索，和角色名字分开" value={edit.name}
              onChange={(event) => setEdit({ ...edit, name: event.target.value })} /></label>}
          {edit.target === "new" && !!library.data?.length && <Select
            aria-label="用草稿更新已有模板" placeholder="或选择要用这份草稿更新的已有模板"
            showSearch={{ optionFilterProp: "label" }} value={null}
            options={library.data.map((item) => ({ value: item.id, label: item.name }))}
            onChange={(id: string) => {
              const item = library.data?.find((row) => row.id === id);
              if (!item) return;
              setSelected("library:" + item.id);
              setEdit({ ...edit, target: "template", name: item.name, originalName: item.name, original: item.card, version: item.version });
            }}
          />}
          <PersonaCardForm value={edit.card} onChange={updateCard} page={phone ? tab : undefined} canEdit={() => !busy} />
        </> : <PersonaDetails card={card} />)}
        {edit && (tab === "lists" || tab === "traits") && <PersonaCardForm value={edit.card}
          onChange={updateCard} page={tab} original={edit.original} baseline={data.effectiveCard} canEdit={() => !busy} />}
        {tab === "compare" && <PersonaComparison active={data.effectiveCard} candidate={preview} />}
        {(edit || tab === "prompt") && <PersonaPreview card={preview} saved={!edit && active ? data : undefined} visible={tab === "prompt"} />}
        {!manager && simulation && <div hidden={tab !== "trial"}><PersonaTrial groupId={groupId} card={preview} /></div>}
      </div>
      {(!phone || (tab === "profile" && !edit) || tab === "traits") && <div className="persona-behavior">
        <span>当前心情 <b>{data.emotion.displayLabel}</b></span>
        <span>表达强度 <b>{Math.round(expression * 100)}%</b></span>
        <span>最多续聊 <b>{behavior.maxFollowupBotTurns - 1} 次</b></span>
        <span>{behavior.allowSpontaneousReaction ? "可主动回应" : "不主动回应"}</span>
      </div>}
    </div>;

  return <div className="persona-workspace" data-phone={phone}>
    {query.error && <QueryErrorAlert error={query.error} onRetry={query.reload} />}
    {library.error && <QueryErrorAlert error={library.error} onRetry={library.reload} />}
    <PersonaLibrary scrubbable={!dirty && !busy} library={library.data ?? []} presets={data.presets} selected={active ? "active" : selected} select={choose}
      pinned={[
        { key: "active", name: data.effectiveCard.name, note: "本群在用", preset: data.effectiveCard.presetId, description: data.summary },
        ...(stored ? [{ key: "stored", name: data.card.name, note: "本群暂存", preset: data.card.presetId, description: data.card.identity }] : []),
      ]}>
      {library.initialLoading && <Spin size="small" />}
      {!manager && <Button className="persona-create" icon={<PlusOutlined />} aria-label="新建人设" disabled={busy} onClick={create}>{phone ? "新建" : "新建人设"}</Button>}
    </PersonaLibrary>
    <section className="persona-stage" aria-label="人设详情">
      <div className="persona-identity">
        <div className="persona-kicker">
          <span>{heading}</span>
          {!phone && (!active || edit ? <button type="button" onClick={() => active ? discard(() => setEdit(undefined)) : choose("active")}>回到本群</button>
            : data.enabled && <button type="button" disabled={busy} onClick={() => void saveGroup(false, data.card)}>跟随全局</button>)}
        </div>
        <div className="persona-title" key={selected} aria-live="polite">
          <h3 title={displayName}>{displayName}</h3>
          {description && <p>{description}</p>}
        </div>
        <PersonaLine key={"line:" + selected} card={preview} />
        {edit ? <div className="persona-actions">
          <Button onClick={showForm} icon={<EditOutlined />}>编辑文字</Button>
          {!manager && edit.target !== "new" && <Button disabled={busy} onClick={() => begin("new")}>另存为</Button>}
        </div> : <div className="persona-actions">
          {phone && <Button onClick={() => { setTab("profile"); setReading(true); }}>查看详情</Button>}
          {!active && <Button type="primary" disabled={busy} onClick={() => useHere(apply)}>{saved ? "恢复使用" : "用于本群"}</Button>}
          {(active || !phone) && <Button type={active ? "primary" : "default"} disabled={busy} onClick={() => begin("group")}
            aria-label={active ? "编辑本群" : "调整后使用"}>
            {active ? "编辑本群" : <span>调整<span className="persona-full-label">后使用</span></span>}
          </Button>}
          {!phone && !manager && template && <Button aria-label="编辑模板" icon={<EditOutlined />} title="编辑模板" disabled={busy} onClick={() => begin("template")} />}
          {!phone && !manager && !template && active && <Button disabled={busy} onClick={() => begin("new")}>存入人设库</Button>}
          {more.length > 0 && <Dropdown trigger={["click"]} menu={{ items: more }}
            classNames={{ root: "persona-actions-menu" }}>
            <Button icon={<EllipsisOutlined />} aria-label="更多人设操作" disabled={busy} />
          </Dropdown>}
        </div>}
      </div>
      <PersonaMixer value={preview} baseline={data.effectiveCard} original={edit?.original ?? card}
        onChange={updateCard} canEdit={() => !busy} />
    </section>
    {phone ? <AgentSheet open={!!edit || reading} title={edit ? heading : title} extra={submit}
      onClose={() => discard(() => { setEdit(undefined); setReading(false); })}>
      <AgentViews label="人设页面" value={tab} onChange={setTab} views={edit ? tabs
        : tabs.map(([key, label]) => [key, ({ profile: "设定", compare: "对比", trial: "试演" } as Record<string, string>)[key] || label])} />
      {inspectorContent}
      {edit && !manager && edit.target !== "new" && (tab === "profile" || conflict) && <Button disabled={busy} onClick={() => begin("new")}>另存为新模板</Button>}
    </AgentSheet> : inspectorContent}
    {!phone && edit && <footer className="persona-save">
      <strong>{heading}</strong>
      <Button disabled={busy} onClick={() => discard(() => setEdit(undefined))}>取消</Button>
      {submit}
    </footer>}
  </div>;
}

function PersonaLine({ card }: { card: PersonaCard }): React.JSX.Element {
  const [sample, setSample] = useState(0);
  const count = card.examples.length;
  const line = count ? sample % count : 0;
  const example = card.examples[line];
  return <div className="persona-line">
    <blockquote key={line} aria-live="polite" data-example={!!example}>
      {example || card.speakingStyle || card.identity || card.personality || "还没有示例台词"}
    </blockquote>
    {count > 1 && <button type="button" aria-label="下一句示例" onClick={() => setSample((line + 1) % count)}>
      {line + 1} / {count} <SwapOutlined />
    </button>}
  </div>;
}
