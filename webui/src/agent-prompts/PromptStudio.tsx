import { DeleteOutlined, DownloadOutlined, ReloadOutlined, UndoOutlined, UploadOutlined, WarningOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Segmented, Skeleton, Tag, Typography } from "antd";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AgentSheet } from "../agent-workspace/AgentSheet";
import { ApiError } from "../api";
import { useWorkspace } from "../workspace";
import { downloadJson } from "../agent-debug/trace-analysis";
import { formatTime, QueryErrorAlert, useApiQuery } from "../shared";
import {
  bulkApply, exportOverrides, fetchBackgroundPrompts, fetchPromptCatalog, fetchPromptStatus,
} from "./prompt-api";
import {
  categoryCounts, filterSections, resetChanges, safetyRemovalChanges, scopedOverride, SECTION_FILTERS,
  type PromptCatalog, type PromptScope, type SectionFilter,
} from "./prompt-meta";
import { PromptCatalogList, sectionPage } from "./PromptCatalogList";
import { GroupScope, PromptSectionEditor } from "./PromptSectionEditor";
import { PromptImport } from "./PromptImport";
import { PromptSnapshotView } from "./PromptSnapshotView";

const { Text, Paragraph } = Typography;

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function usePromptParams(): {
  scope: PromptScope;
  category: string;
  filter: SectionFilter;
  query: string;
  sectionId: string;
  page: number;
  update: (patch: Record<string, string | null>) => void;
} {
  const [searchParams, setSearchParams] = useSearchParams();
  const scope = searchParams.get("prompts.scope") === "group" ? "group" : "global";
  const category = searchParams.get("prompts.cat") ?? "all";
  const filter = (searchParams.get("prompts.filter") ?? "all") as SectionFilter;
  const query = searchParams.get("prompts.q") ?? "";
  const sectionId = searchParams.get("prompts.section") ?? "";
  const update = (patch: Record<string, string | null>): void => {
    const next = new URLSearchParams(searchParams);
    if (["prompts.cat", "prompts.filter", "prompts.q"].some((key) => key in patch)) next.delete("prompts.page");
    for (const [key, value] of Object.entries(patch)) {
      if (value === null || value === "" || (key === "prompts.cat" && value === "all") || (key === "prompts.filter" && value === "all") || (key === "prompts.scope" && value === "global")) next.delete(key);
      else next.set(key, value);
    }
    setSearchParams(next, { replace: true });
  };
  const page = Math.max(1, Math.floor(Number(searchParams.get("prompts.page"))) || 1);
  return { scope, category, filter, query, sectionId, page, update };
}

function BackgroundPrompts({ onOpen }: { onOpen: (id: string) => void }): React.JSX.Element {
  const query = useApiQuery({
    queryKey: ["agent-background-prompts"],
    fetcher: (signal) => fetchBackgroundPrompts(signal),
  });
  return <section className="pst-background">
    <div className="pst-section-head">
      <span>全进程最近 16 次记忆整理、周摘要和收图转述等请求</span>
      <Button onClick={query.reload} loading={query.refreshing} icon={<ReloadOutlined />}>刷新</Button>
    </div>
    {query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : query.data ? <PromptSnapshotView onOpenSection={onOpen} newestFirst snapshots={query.data.prompts} filenamePrefix="background" emptyHint="最近还没有后台请求" />
      : <Skeleton active paragraph={{ rows: 3 }} />}
  </section>;
}

export function PromptStudio({ groupId, simulation = true }: { groupId: string; simulation?: boolean }): React.JSX.Element {
  const { message, modal } = AntApp.useApp();
  const params = usePromptParams();
  const { platforms } = useWorkspace();
  const [manage, setManage] = useState(false);
  const [background, setBackground] = useState(false);
  const { scope, category, filter, query, sectionId } = params;
  const [importOpen, setImportOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const catalog = useApiQuery<PromptCatalog>({
    queryKey: ["agent-prompt-catalog", groupId],
    fetcher: (signal) => fetchPromptCatalog(groupId, signal),
    invalidation: { resources: ["agent_prompts"] },
  });
  const status = useApiQuery({
    queryKey: ["agent-prompt-status"],
    fetcher: (signal) => fetchPromptStatus(signal),
  });
  const rows = catalog.data?.sections ?? [];
  const counts = useMemo(() => categoryCounts(rows), [rows]);
  const visible = useMemo(() => filterSections(rows, { category, filter, query }), [rows, category, filter, query]);
  const editing = rows.find((row) => row.id === sectionId) ?? null;
  const revision = catalog.data?.revision ?? 0;
  const scopeCount = rows.filter((row) => scopedOverride(row, scope)).length;
  const safetyGone = rows.filter((row) => row.safety && (row.effectiveMode === "disable" || row.effectiveMode === "replace"));

  useEffect(() => {
    if (sectionId && rows.length && !editing) message.warning(`没有找到分段 ${sectionId}`);
  }, [sectionId, rows.length, editing, message]);

  const reload = (): void => { catalog.reload(); status.reload(); };

  const runBulk = async (changes: Array<{ sectionId: string; mode: string; text?: string; note?: string }>, done: string, confirmSafety = false): Promise<boolean> => {
    setBusy(true);
    try {
      const result = await bulkApply({ scope, groupId, changes, confirmSafety, expectedRevision: revision });
      message.success(`${done}（${result.changed} 处）`);
      reload();
      return true;
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 409) { message.warning("别处刚改过提示词，已刷新，请重试"); reload(); } else message.error(errorText(reason));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const removeSafety = (): void => {
    const changes = safetyRemovalChanges(rows, scope);
    if (changes.length === 0) { message.info("这一层的安全分段已经全部删除了"); return; }
    modal.confirm({
      title: `删除${scope === "group" ? "本群" : "全局"}全部 ${changes.length} 个安全分段？`,
      icon: <WarningOutlined />,
      content: <div>
        <Paragraph>模型将不再看到防注入、保密、诚实、工具边界等约束。下面这些代码层保护<Text strong>不受影响</Text>：工具权限分级与二次校验、特权配额、critical 动作门槛、出站消息校验、隐私退出过滤。</Paragraph>
        <Paragraph type="secondary">之后可以随时点“恢复默认”或单独恢复某一段。</Paragraph>
      </div>,
      okText: "确认删除",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: () => runBulk(changes, "已删除安全分段", true),
    });
  };

  const resetScope = (): void => {
    const changes = resetChanges(rows, scope, category);
    if (changes.length === 0) { message.info("这一层没有覆盖"); return; }
    modal.confirm({
      title: `${scope === "group" ? "本群恢复继承全局" : "全局恢复代码默认"}？`,
      content: `将去掉${category === "all" ? "" : `「${counts[category] ? rows.find((row) => row.category === category)?.categoryLabel : category}」里`} ${changes.length} 处覆盖。修改历史会保留。`,
      okText: "恢复",
      cancelText: "取消",
      onOk: () => runBulk(changes, scope === "group" ? "已恢复继承" : "已恢复默认"),
    });
  };

  const doExport = async (): Promise<void> => {
    try {
      const data = await exportOverrides(scope, groupId);
      downloadJson(`yawnbot-prompts-${scope === "group" ? groupId : "global"}.json`, data);
    } catch (reason) {
      message.error(errorText(reason));
    }
  };

  if (catalog.error && !catalog.data) return <QueryErrorAlert error={catalog.error} onRetry={reload} />;
  if (!catalog.data) return <Skeleton active paragraph={{ rows: 12 }} />;
  const data = catalog.data;
  const page = sectionPage(visible, sectionId, params.page);
  const changeScope = (next: PromptScope) => params.update({ "prompts.scope": next });
  return <div className="pst dbg">
    <header className="pst-top">
      <div className="pst-top-row">
        <h3>提示词工作台</h3>
        <Segmented value={background ? "requests" : "sections"} onChange={(value) => setBackground(value === "requests")}
          options={[{ value: "sections", label: "分段目录" }, { value: "requests", label: "后台请求" }]} />
        {!background && <Button type="text" icon={<ReloadOutlined />} aria-label="刷新提示词" onClick={reload} loading={catalog.refreshing} />}
      </div>
      {!background && <Button type="text" onClick={() => setManage(true)} aria-label="版本与批量管理">管理</Button>}
      <AgentSheet title="版本与批量管理" open={manage} onClose={() => setManage(false)}>
        <div className="pst-management">
          <GroupScope scope={scope} onChange={changeScope} />
          <div className="pst-kpis">
            <div className="pst-counts">
              <strong>共 {data.summary.total} 段</strong>
              <span>全局修改 {data.summary.globalOverrides}</span><span>本群修改 {data.summary.groupOverrides}</span>
              <span>已删除 {data.summary.disabled}</span>
            </div>
            <span>版本 {data.promptVersion} / #{data.revision}{data.updatedAt ? ` · ${formatTime(data.updatedAt)}` : ""}</span>
            {status.data && <span>抓取{status.data.capture.enabled
              ? `已开启，保留最近 ${status.data.capture.tracesWithPrompts} 条追踪，每条最多 ${status.data.capture.perTrace} 次请求，每次 ${status.data.capture.snapshotChars.toLocaleString()} 字符`
              : "已关闭（AGENT_TRACE_PROMPT_CAPTURE=off）"}</span>}
            {platforms?.includes("qq") !== false && !!data.privateSections &&
              <Link to="/private-agent">管理 {data.privateSections} 个私聊专属分段</Link>}
          </div>
          <div className="pst-actions">
            <Button icon={<DownloadOutlined />} onClick={() => void doExport()}>导出{scope === "group" ? "本群" : "全局"}覆盖</Button>
            <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>导入</Button>
            <Button icon={<UndoOutlined />} onClick={resetScope} disabled={busy || !scopeCount}>{scope === "group" ? "本群恢复继承" : "恢复默认"}{category !== "all" ? "（当前分类）" : ""}</Button>
            <Button danger icon={<DeleteOutlined />} onClick={removeSafety} disabled={busy}>一键删除安全上下文</Button>
          </div>
        </div>
      </AgentSheet>
      {data.loadError && <Alert type="error" showIcon title="覆盖文件读取失败，当前按代码默认运行" description={`${data.storeFile}：${data.loadError}`} />}
      {safetyGone.length > 0 && <Alert
        type="warning"
        showIcon
        title={`在本群生效的设置里，有 ${safetyGone.length} 个安全分段被删除或替换`}
        description={<span>{safetyGone.map((row) => <Tag key={row.id} color="red" className="pst-link-tag" onClick={() => params.update({ "prompts.section": row.id })}>{row.title}</Tag>)}</span>}
      />}
    </header>
    {background ? <BackgroundPrompts onOpen={(id) => params.update({ "prompts.section": id })} /> : <PromptCatalogList rows={visible} groups={data.categories}
      counts={counts} filters={SECTION_FILTERS} group={category} filter={filter} query={query} selected={sectionId} page={page}
      onChange={(key, value) => params.update({ [`prompts.${key === "group" ? "cat" : key}`]: value })}
      onEdit={(id) => params.update({ "prompts.section": id })} />}
    {editing && <PromptSectionEditor target={{ scope, groupId, simulation, changeScope }} key={`${editing.id}-${scope}-${groupId}`} row={editing}
      revision={revision}
      onClose={() => params.update({ "prompts.section": null, "prompts.page": page === 1 ? null : String(page) })}
      onSaved={reload}
    />}

    {importOpen && <PromptImport rows={rows} target={scope === "group" ? `本群（${groupId}）` : "所有群"}
      busy={busy} onImport={(changes, confirm) => runBulk(changes, "导入完成", confirm)} onClose={() => setImportOpen(false)} />}
  </div>;
}
