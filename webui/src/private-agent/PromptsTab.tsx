import { DownloadOutlined, ReloadOutlined, RiseOutlined, SafetyCertificateOutlined, UndoOutlined, UploadOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Input, Popconfirm, Select, Skeleton, Switch, Tag, Typography } from "antd";
import { useMemo, useState } from "react";
import { PagedRows } from "../agent-workspace/PagedRows";
import { AgentSheet, AgentViews } from "../agent-workspace/AgentSheet";
import { ApiError } from "../api";
import { downloadJson } from "../agent-debug/trace-analysis";
import { MODE_META, modeLabel, scopedOverride, type PromptMode } from "../agent-prompts/prompt-meta";
import { PromptCatalogList, sectionPage } from "../agent-prompts/PromptCatalogList";
import { PromptSectionEditor } from "../agent-prompts/PromptSectionEditor";
import { PromptImport } from "../agent-prompts/PromptImport";
import { formatTime, QueryErrorAlert, useApiQuery } from "../shared";
import { privateApi, type PrivatePipeline, type PrivatePromptCatalog, type PrivateScope } from "./private-api";
import {
  filterPrivateSections, groupCounts, ISSUE_META, issueScopeLabel, PIPELINE_TOOLS_LABELS, PIPELINE_WHERE_LABELS,
  PRIVATE_FILTERS, type PrivateFilter, worstIssue,
} from "./private-meta";

const { Text, Paragraph } = Typography;

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export interface PromptsParams {
  userId: string;
  group: string;
  filter: PrivateFilter;
  query: string;
  pipeline: string;
  page: number;
  sectionId: string;
  update: (patch: Record<string, string | null>) => void;
}

function PipelineMap({
  pipelines,
  active,
  onPick,
  onOpen,
}: {
  pipelines: PrivatePipeline[];
  active: string;
  onPick: (key: string) => void;
  onOpen: (sectionId: string) => void;
}): React.JSX.Element {
  const current = pipelines.find((item) => item.key === active) ?? pipelines[0];
  return <section className="dbg-panel pa-pipeline" aria-label="私聊链路">
    <div className="pst-section-head">
      <Text type="secondary">点分段可以编辑，灰色分段只在满足条件时出现。</Text>
    </div>
    <Select aria-label="私聊链路"
      value={current?.key}
      onChange={(value) => onPick(String(value))}
      options={pipelines.map((item) => ({ value: item.key, label: `${item.label} · ${item.tokens.always}` }))}
      className="pa-pipeline-switch"
    />
    {current && <>
      <Paragraph type="secondary" className="pa-pipeline-desc">
        {current.description} 触发：{current.trigger}。工具：{PIPELINE_TOOLS_LABELS[current.tools] ?? current.tools}
        {current.toolSections.length > 0 ? `（${current.toolSections.length} 个描述，约 ${current.tokens.tools} Token）` : ""}。
        固定部分约 <Text strong>{current.tokens.always}</Text> Token，条件部分最多再加 {current.tokens.conditional}。
      </Paragraph>
      <PagedRows key={current.key} rows={current.steps} phoneSize={4}>{(steps) => <ol className="pa-steps">
        {steps.map((step, index) => <li key={`${step.sectionId}-${index}`} className={`pa-step${step.condition ? " is-conditional" : ""}${step.mode === "disable" ? " is-disabled" : ""}`}>
          <button type="button" onClick={() => onOpen(step.sectionId)} className="pa-step-btn" data-step={current.steps.indexOf(step) + 1}>
            <span className="pa-step-where">{PIPELINE_WHERE_LABELS[step.where] ?? step.where}</span>
            <span className="pa-step-title">{step.safety && <SafetyCertificateOutlined className="pst-safety-icon" />}{step.title}</span>
            {step.condition && <span className="pa-step-cond">{step.condition}</span>}
            <span className="pa-step-meta">
              {step.mode !== "default" && <Tag color={MODE_META[step.mode as PromptMode]?.color}>{step.scope === "user" ? "本人" : "全局"}{modeLabel(step.mode)}</Tag>}
              <Text type="secondary" className="dbg-small">{step.tokens} Token</Text>
            </span>
          </button>
        </li>)}
      </ol>}</PagedRows>
    </>}
  </section>;
}

function OverrideUsers({ revision, onPick, onChanged }: { revision: number; onPick: (userId: string) => void; onChanged: () => void }): React.JSX.Element {
  const { message } = AntApp.useApp();
  const query = useApiQuery({
    queryKey: ["private-prompt-users", revision],
    fetcher: (signal) => privateApi.overrideUsers(signal),
    invalidation: { resources: ["private_agent_prompts"] },
  });
  const rows = query.data ?? [];
  const act = async (work: () => Promise<unknown>, done: string): Promise<void> => {
    try { await work(); message.success(done); onChanged(); query.reload(); }
    catch (reason) { message.error(errorText(reason)); }
  };
  return <section className="dbg-panel pa-users">
    <div className="pst-section-head"><Text strong>单独改过提示词的用户</Text><Text type="secondary" className="dbg-small">{rows.length} 位</Text></div>
    {rows.length === 0
      ? <Text type="secondary">还没有。在上面填一位用户的 QQ，就能只给他改私聊提示词。</Text>
      : <PagedRows rows={rows} phoneSize={4}>{(page) => <ul className="pa-user-list">
        {page.map((row) => <li key={row.userId}>
          <button type="button" className="pa-user-btn" onClick={() => onPick(row.userId)}>{row.userId}</button>
          <Text type="secondary" className="dbg-small">{row.count} 处{row.safety ? ` · ${row.safety} 处安全段` : ""}{row.updatedAt ? ` · ${formatTime(row.updatedAt)}` : ""}</Text>
          <span className="dbg-grow" />
          <Popconfirm title={`把 ${row.userId} 的 ${row.count} 处覆盖提升为全局？`} description="所有私聊都会用这些改动，并从他的本人层删掉。" onConfirm={() => act(() => privateApi.promote(row.userId, { expectedRevision: revision, confirmSafety: row.safety > 0 }), "已提升为全局")}>
            <Button size="small" icon={<RiseOutlined />}>提升为全局</Button>
          </Popconfirm>
          <Popconfirm title={`清空 ${row.userId} 的全部本人覆盖？`} onConfirm={() => act(() => privateApi.resetUser(row.userId, revision), "已清空")}>
            <Button size="small" danger icon={<UndoOutlined />}>清空</Button>
          </Popconfirm>
        </li>)}
      </ul>}</PagedRows>}
  </section>;
}

export function PromptsTab({ params }: { params: PromptsParams }): React.JSX.Element {
  const { message, modal } = AntApp.useApp();
  const { userId, group, filter, query, pipeline, sectionId } = params;
  const scope: PrivateScope = userId ? "user" : "global";
  const [userInput, setUserInput] = useState(userId);
  const [importOpen, setImportOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [issuesOpen, setIssuesOpen] = useState(false);
  const [manage, setManage] = useState(false);
  const [pane, setPane] = useState("versions");
  const [pipelineFocus, setPipelineFocus] = useState(false);
  const catalog = useApiQuery<PrivatePromptCatalog>({
    queryKey: ["private-prompt-catalog", userId],
    fetcher: (signal) => privateApi.catalog(userId, signal),
    invalidation: { resources: ["private_agent_prompts"] },
  });
  const rows = catalog.data?.sections ?? [];
  const counts = useMemo(() => groupCounts(rows), [rows]);
  const visible = useMemo(() => filterPrivateSections(rows, { group, filter, query, pipeline: pipelineFocus ? pipeline || "turn" : "" }), [rows, group, filter, query, pipeline, pipelineFocus]);
  const editing = rows.find((row) => row.id === sectionId) ?? null;
  const revision = catalog.data?.revision ?? 0;

  const runBulk = async (changes: Array<{ sectionId: string; mode: string; text?: string; note?: string }>, done: string, confirmSafety = false): Promise<boolean> => {
    setBusy(true);
    try {
      const result = await privateApi.bulk({ scope, userId, changes, confirmSafety, expectedRevision: revision });
      message.success(`${done}（${result.changed} 处）`);
      catalog.reload();
      return true;
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) { message.warning("别处刚改过提示词，已刷新，请重试"); catalog.reload(); } else message.error(errorText(reason));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const resetLayer = (): void => {
    const changes = rows.filter((row) => scopedOverride(row, scope) && (group === "all" || row.group === group)).map((row) => ({ sectionId: row.id, mode: "inherit" }));
    if (changes.length === 0) { message.info("这一层没有覆盖"); return; }
    modal.confirm({
      title: scope === "user" ? `用户 ${userId} 恢复继承全局？` : "私聊全局恢复代码默认？",
      content: `将去掉 ${changes.length} 处覆盖，修改历史会保留。`,
      okText: "恢复",
      cancelText: "取消",
      onOk: () => runBulk(changes, scope === "user" ? "已恢复继承" : "已恢复默认"),
    });
  };

  const doExport = async (): Promise<void> => {
    try { downloadJson(`yawnbot-private-prompts-${scope === "user" ? userId : "global"}.json`, await privateApi.exportOverrides(scope, userId)); }
    catch (reason) { message.error(errorText(reason)); }
  };

  const pickUser = (value: string): void => {
    const clean = value.trim();
    if (clean && !/^\d{5,12}$/.test(clean)) { message.warning("请输入 5–12 位 QQ 号"); return; }
    setUserInput(clean);
    setManage(false);
    params.update({ "pa.user": clean || null, "pa.section": null });
  };

  if (catalog.error && !catalog.data) return <QueryErrorAlert error={catalog.error} onRetry={catalog.reload} />;
  if (!catalog.data) return <Skeleton active paragraph={{ rows: 10 }} />;
  const data = catalog.data;
  const worst = worstIssue(data.issues);
  const page = sectionPage(visible, sectionId, params.page);

  return <div className="pst dbg pa-prompts">
    <header className="pst-top">
      <div className="pst-top-row">
        <h3>私聊提示词注册表</h3>
        <strong className="pst-user-label">{userId ? `用户 ${userId}` : "所有私聊"}</strong>
        <Button type="text" icon={<ReloadOutlined />} aria-label="刷新私聊提示词" onClick={catalog.reload} loading={catalog.refreshing} />
      </div>
      <Button type="text" aria-label="版本与批量管理" onClick={() => setManage(true)}>管理</Button>
      <div className="pst-scope pst-user">
        {userId && <Button type="text" onClick={() => pickUser("")}>返回全局</Button>}
        <Input.Search value={userInput} onChange={(event) => setUserInput(event.target.value)} onSearch={pickUser}
          placeholder="输入 QQ 单独设置" inputMode="numeric" enterButton="切换" allowClear aria-label="按用户查看" className="pa-user-search" />
      </div>
      <AgentSheet title="私聊提示词管理" open={manage} onClose={() => setManage(false)}>
        <AgentViews label="提示词管理" value={pane} onChange={setPane}
          views={[["versions", "版本"], ["users", "用户"], ["pipeline", "请求顺序"]]} />
        {pane === "versions" && <div className="pst-management">
        <div className="pst-kpis">
          <span>共 {data.summary.total} 段 · 全局修改 {data.summary.globalOverrides} · 已删除 {data.summary.disabled}</span>
          {userId && <span>用户 {userId} 单独修改 {data.summary.userOverrides} 段</span>}
          <span>{data.summary.usersWithOverrides} 人有单独设置 · 版本 #{data.revision}{data.updatedAt ? ` · ${formatTime(data.updatedAt)}` : ""}</span>
        </div>
        <div className="pst-actions">
          <Button icon={<DownloadOutlined />} onClick={() => void doExport()}>导出{scope === "user" ? "本人" : "全局"}覆盖</Button>
          <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>导入</Button>
          <Button icon={<UndoOutlined />} onClick={resetLayer} disabled={busy}>{scope === "user" ? "本人恢复继承" : "恢复默认"}{group !== "all" ? "（当前分组）" : ""}</Button>
        </div>
        </div>}
        {pane === "users" && <OverrideUsers revision={revision} onPick={pickUser} onChanged={catalog.reload} />}
        {pane === "pipeline" && <>
          <label className="pa-switch"><Switch checked={pipelineFocus} onChange={setPipelineFocus} aria-label="只看当前链路" />目录只看当前链路</label>
          <PipelineMap pipelines={data.pipelines} active={pipeline || "turn"} onPick={(key) => params.update({ "pa.pipe": key === "turn" ? null : key })}
            onOpen={(id) => { setManage(false); params.update({ "pa.section": id }); }} />
        </>}
      </AgentSheet>
      {data.loadError && <Alert type="error" showIcon title="覆盖文件读取失败，当前按代码默认运行" description={data.loadError} />}
      {worst && <Alert
        type={ISSUE_META[worst].alert}
        showIcon
        title={`体检发现 ${data.issues.length} 个问题`}
        description={worst === "danger" ? data.issues.find((item) => item.level === worst)?.message : undefined}
        action={<Button type="text" onClick={() => setIssuesOpen(true)}>查看</Button>}
      />}
      <AgentSheet title="提示词问题" open={issuesOpen} onClose={() => setIssuesOpen(false)}>
        <PagedRows rows={data.issues}>{(issues) => <ul className="pa-issues">
          {issues.map((issue, index) => <li key={`${issue.code}-${issue.sectionId}-${index}`}>
            <Tag color={ISSUE_META[issue.level].color}>{ISSUE_META[issue.level].label}</Tag>
            <button type="button" className="pa-link" onClick={() => { setIssuesOpen(false); params.update({ "pa.section": issue.sectionId }); }}>{rows.find((row) => row.id === issue.sectionId)?.title ?? issue.sectionId}</button>
            <Text type="secondary">{issueScopeLabel(issue.scope)} · {issue.message}</Text>
          </li>)}
        </ul>}</PagedRows>
      </AgentSheet>
    </header>
    {pipelineFocus && <Button onClick={() => setPipelineFocus(false)}>
      仅显示{data.pipelines.find((item) => item.key === (pipeline || "turn"))?.label} · 取消筛选
    </Button>}
    <PromptCatalogList rows={visible} groups={data.groups} counts={counts} filters={PRIVATE_FILTERS}
      group={group} filter={filter} query={query} selected={sectionId} page={page}
      onChange={(key, value) => params.update({ [`pa.${key}`]: key !== "q" && value === "all" ? null : value, ...(key !== "page" && { "pa.page": null }) })}
      onEdit={(id) => params.update({ "pa.section": id })} />
    {editing && <PromptSectionEditor key={`${editing.id}-${scope}-${userId}`} row={editing} target={{ scope, userId }}
      revision={revision}
      onClose={() => params.update({ "pa.section": null, "pa.page": page === 1 ? null : String(page) })}
      onSaved={catalog.reload}
    />}

    {importOpen && <PromptImport privateChat rows={rows} target={userId ? `用户 ${userId} 的私聊` : "所有私聊"}
      busy={busy} onImport={(changes, confirm) => runBulk(changes, "导入完成", confirm)} onClose={() => setImportOpen(false)} />}
  </div>;
}
