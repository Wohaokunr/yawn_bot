// 人物关系面板外壳：指标条 + 工具栏（视图/搜索/筛选/导出/新增）+ 六个视图（含 Bot 视角） + 共享抽屉。
// 视图与筛选写进 URL（relations.*），刷新或分享链接能回到同一现场；写操作统一在这里完成后刷新各数据源。
import {
  AppstoreOutlined, BulbOutlined, RobotOutlined, CloseOutlined, DeploymentUnitOutlined, DownloadOutlined, FilterOutlined,
  MoreOutlined, PlusOutlined, ReloadOutlined, TeamOutlined, UnorderedListOutlined,
} from "@ant-design/icons";
import {
  App as AntApp, Badge, Button, Dropdown, Input, Popover, Segmented, Select, Slider, Space, Spin, Tag, Tooltip, Typography,
} from "antd";
import type { InputRef } from "antd";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AgentSheet, AgentViews } from "../agent-workspace/AgentSheet";
import { useAgentPage } from "../agent-workspace/PagedRows";
import { hasWorkspaceOverlay } from "../agent-workspace/shortcuts";
import { api } from "../api";
import { RELATION_SOURCE_META } from "../agent-meta";
import { nodeDisplayName, relationTypeColor, relationTypeLabel, withAgentContacts } from "../relation-meta";
import { QueryErrorAlert, useApiQuery } from "../shared";
import type { AgentRelationGraph, AgentRelationItem, AgentRelationListItem, AgentRelationSummary } from "../types";
import { EdgeDetailDrawer, MemberDrawer } from "../relations/RelationDetailDrawers";
import { RelationEditorDrawer } from "../relations/RelationEditorDrawer";
import { RelationMetrics } from "../relations/RelationMetrics";
import { RelationTableView, type RelationTableState } from "../relations/RelationTableView";
import { downloadText, relationsToCsv } from "../relations/analysis/export";
import { filterEdges, RELATION_TYPE_PRESETS } from "../relations/analysis/records";
import {
  activeFilterCount, RELATION_VIEWS, type RelationCreatePrefill, type RelationFilters,
  type RelationsContext, type RelationsView,
} from "../relations/relations-context";

const { Text } = Typography;

// 重视图按需加载：列表视图首屏不拉 d3 与分析代码。
const LazyRelationGraphView = lazy(() =>
  import("../relation-graph").then(({ RelationGraphView }) => ({ default: RelationGraphView })),
);
const LazyMembersView = lazy(() => import("../relations/RelationMembersView").then((mod) => ({ default: mod.RelationMembersView })));
const LazyMatrixView = lazy(() => import("../relations/RelationMatrixView").then((mod) => ({ default: mod.RelationMatrixView })));
const LazyInsightsView = lazy(() => import("../relations/insights/RelationInsightsView").then((mod) => ({ default: mod.RelationInsightsView })));
const LazyBondView = lazy(() => import("../relations/RelationBondView").then((mod) => ({ default: mod.RelationBondView })));

const VIEW_ICONS: Record<RelationsView, React.ReactNode> = {
  table: <UnorderedListOutlined />,
  graph: <DeploymentUnitOutlined />,
  members: <TeamOutlined />,
  matrix: <AppstoreOutlined />,
  insights: <BulbOutlined />,
  bot: <RobotOutlined />,
};
const VIEW_KEYS = new Set(RELATION_VIEWS.map((view) => view.key));

function readFilters(params: URLSearchParams, readOnly: boolean): RelationFilters {
  const number = (key: string) => {
    const raw = params.get(key);
    if (raw === null || raw === "") return null;
    const value = Number(raw);
    return Number.isFinite(value) ? Math.min(Math.max(value, 0), 1) : null;
  };
  return {
    type: params.get("relations.type") ?? "",
    source: readOnly ? "" : params.get("relations.source") ?? "",
    member: params.get("relations.member") ?? "",
    search: params.get("relations.q") ?? "",
    minConfidence: number("relations.min"),
    maxConfidence: number("relations.max"),
  };
}

const FILTER_PARAM: Record<keyof RelationFilters, string> = {
  type: "relations.type",
  source: "relations.source",
  member: "relations.member",
  search: "relations.q",
  minConfidence: "relations.min",
  maxConfidence: "relations.max",
};

function isTypingTarget(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return !!element && (element.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(element.tagName));
}

export function RelationsPanel({
  groupId,
  readOnly = false,
  rosterOnly = false,
  defaultView = "table",
}: {
  groupId: string;
  readOnly?: boolean;
  rosterOnly?: boolean;
  defaultView?: RelationsView;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedView = searchParams.get("relations.view") ?? defaultView;
  const view: RelationsView = VIEW_KEYS.has(requestedView as RelationsView) ? requestedView as RelationsView : defaultView;
  const filters = useMemo(() => readFilters(searchParams, readOnly), [searchParams, readOnly]);
  const [sheet, setSheet] = useState("");
  const [options, setOptions] = useState<Omit<RelationTableState, "page">>({ pageSize: 20, sort: "confidence", order: "desc" });
  const { phone, page, pageSize, setPage } = useAgentPage(5, options.pageSize);
  const table = { ...options, page, pageSize };
  const updateTable = ({ page = 1, ...patch }: Partial<RelationTableState>) => {
    setPage(page);
    setOptions({ ...options, ...patch });
  };
  const [searchDraft, setSearchDraft] = useState(filters.search);
  const [editorMode, setEditorMode] = useState<"create" | "edit" | null>(null);
  const [prefill, setPrefill] = useState<RelationCreatePrefill | undefined>();
  const [editing, setEditing] = useState<AgentRelationItem | null>(null);
  const [detailEdge, setDetailEdge] = useState<AgentRelationListItem | null>(null);
  const [memberId, setMemberId] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [focusRequest, setFocusRequest] = useState<{ userId: string; nonce: number } | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<InputRef>(null);

  const writeParams = useCallback((mutate: (next: URLSearchParams) => void) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      mutate(next);
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  const setView = useCallback((value: RelationsView) => {
    setSheet("");
    writeParams((next) => {
      next.set("relations.view", value);
      next.delete("relations.topic");
    });
  }, [writeParams]);

  const patchFilters = useCallback((patch: Partial<RelationFilters>, target?: RelationsView) => {
    writeParams((next) => {
      if (target) next.set("relations.view", target);
      for (const [key, value] of Object.entries(patch) as Array<[keyof RelationFilters, RelationFilters[keyof RelationFilters]]>) {
        if (value === null || value === "" || value === undefined) next.delete(FILTER_PARAM[key]);
        else next.set(FILTER_PARAM[key], String(value));
      }
    });
    setPage(1);
    if (patch.search !== undefined) setSearchDraft(patch.search);
    setSheet((current) => current === "summary" ? "" : current);
  }, [writeParams, setPage]);

  const resetFilters = useCallback(() => {
    writeParams((next) => Object.values(FILTER_PARAM).forEach((key) => next.delete(key)));
    setSearchDraft("");
    setPage(1);
  }, [writeParams, setPage]);

  // 搜索框防抖写回 URL，避免每敲一个字就请求一次。
  useEffect(() => {
    if (searchDraft === filters.search) return undefined;
    const timer = window.setTimeout(() => patchFilters({ search: searchDraft.trim() }), 320);
    return () => window.clearTimeout(timer);
  }, [searchDraft, filters.search, patchFilters]);

  // 洞察、图谱、Bot 视图各自展示概况，首屏不重复加载关系表与统计区。
  const showMetrics = view === "table" || view === "members" || view === "matrix";
  const graph = useApiQuery({
    enabled: (view !== "table" && view !== "bot") || memberId !== null,
    queryKey: ["agent-relation-graph", groupId, readOnly],
    keepPreviousData: false,
    fetcher: (signal) => api<AgentRelationGraph>(`/agent/groups/${groupId}/relations/graph`, { signal }).then((response) => response.data),
    invalidation: { resources: ["agent_relation", "agent_bond", "agent_memory", "agent_config", "agent_member_data", "agent_group_data"], scope: { groupId } },
  });

  const listQuery = useApiQuery({
    enabled: view === "table",
    queryKey: ["agent-relations", groupId, readOnly, table, filters],
    fetcher: (signal) => {
      const params = new URLSearchParams({
        page: String(table.page),
        pageSize: String(table.pageSize),
        search: filters.search,
        sort: table.sort,
        order: table.order,
      });
      if (filters.type) params.set("type", filters.type);
      if (filters.source && !readOnly) params.set("source", filters.source);
      if (filters.member) params.set("member", filters.member);
      if (filters.minConfidence !== null) params.set("minConfidence", String(filters.minConfidence));
      if (filters.maxConfidence !== null) params.set("maxConfidence", String(filters.maxConfidence));
      return api<AgentRelationListItem[]>(`/agent/groups/${groupId}/relations?${params.toString()}`, { signal })
        .then((response) => ({ rows: response.data, total: response.meta.total ?? 0, pageSize }));
    },
    invalidation: { resources: ["agent_relation", "agent_member_data", "agent_group_data"], scope: { groupId } },
  });
  const summaryQuery = useApiQuery({
    enabled: showMetrics && (!phone || sheet === "summary"),
    queryKey: ["agent-relation-summary", groupId, readOnly],
    keepPreviousData: false,
    fetcher: (signal) => api<AgentRelationSummary>(`/agent/groups/${groupId}/relations/summary`, { signal }).then((response) => response.data),
    invalidation: { resources: ["agent_relation", "agent_member_data", "agent_group_data"], scope: { groupId } },
  });
  const typesQuery = useApiQuery({
    queryKey: ["agent-relation-types", groupId, readOnly],
    fetcher: (signal) => api<string[]>(`/agent/groups/${groupId}/relations/types`, { signal }).then((response) => response.data),
    invalidation: { resources: ["agent_relation", "agent_member_data", "agent_group_data"], scope: { groupId } },
  });

  const nameOf = useMemo(() => {
    const names = new Map<string, string>();
    for (const row of listQuery.data?.rows ?? []) {
      if (row.subjectName) names.set(row.subjectUserId, row.subjectName);
      if (row.objectName) names.set(row.objectUserId, row.objectName);
    }
    for (const node of graph.data?.nodes ?? []) names.set(node.userId, nodeDisplayName(node, node.userId));
    for (const agent of graph.data?.agents ?? []) {
      for (const contact of agent.contacts) names.set(contact.userId, contact.name);
    }
    return (userId: string) => names.get(userId) ?? userId;
  }, [graph.data, listQuery.data]);

  const locked = readOnly || listQuery.stale || graph.stale;
  const refreshAll = useCallback(() => {
    listQuery.reload();
    summaryQuery.reload();
    typesQuery.reload();
    graph.reload();
  }, [listQuery, summaryQuery, typesQuery, graph]);

  const removeEdges = useCallback(async (ids: string[]): Promise<boolean> => {
    if (locked || ids.length === 0) return false;
    try {
      if (ids.length === 1) {
        await api(`/agent/groups/${groupId}/relations/${ids[0]}`, { method: "DELETE" });
        message.success("关系边已删除");
      } else {
        const result = await api<{ deleted: number; missing: number }>(`/agent/groups/${groupId}/relations/batch-delete`, {
          method: "POST",
          body: JSON.stringify({ ids }),
        });
        message.success(`已删除 ${result.data.deleted} 条关系边${result.data.missing ? `，${result.data.missing} 条已不存在` : ""}`);
      }
      setDetailEdge((current) => (current && ids.includes(current.id) ? null : current));
      refreshAll();
      return true;
    } catch (error) {
      message.error((error as Error).message);
      return false;
    }
  }, [locked, groupId, message, refreshAll]);

  const createReverse = useCallback(async (edges: AgentRelationItem[]) => {
    if (locked || edges.length === 0) return;
    try {
      const { data } = await api<{ created: number; existing: number; missing: number }>(
        `/agent/groups/${groupId}/relations/batch-reverse`,
        { method: "POST", body: JSON.stringify({ ids: edges.map((edge) => edge.id) }) },
      );
      const parts = [`补全 ${data.created} 条反向关系`];
      if (data.existing) parts.push(`${data.existing} 条已存在`);
      if (data.missing) parts.push(`${data.missing} 条不再可见`);
      message.success(parts.join("，"));
      refreshAll();
    } catch (error) {
      message.error((error as Error).message);
    }
  }, [locked, groupId, message, refreshAll]);

  const focusInGraph = useCallback((userId: string) => {
    setMemberId(null);
    setDetailEdge(null);
    writeParams((next) => {
      next.set("relations.view", "graph");
      Object.values(FILTER_PARAM).forEach((key) => next.delete(key));
    });
    setSearchDraft("");
    setFocusRequest({ userId, nonce: Date.now() });
  }, [writeParams]);

  const openCreate = useCallback((value?: RelationCreatePrefill) => {
    if (locked) return;
    setPrefill(value);
    setEditorMode("create");
  }, [locked]);
  const openEdit = useCallback((edge: AgentRelationItem) => {
    if (locked) return;
    setDetailEdge(null);
    setEditing(edge);
    setEditorMode("edit");
  }, [locked]);

  const ctx: RelationsContext = {
    groupId,
    readOnly,
    locked,
    graph,
    filters,
    nameOf,
    patchFilters,
    openEdge: (edge) => { setMemberId(null); setDetailEdge(edge); },
    openMember: (userId) => { setDetailEdge(null); setMemberId(userId); },
    openCreate,
    openEdit,
    removeEdges,
    createReverse,
    focusInGraph,
    setView,
    openReview: () => {
      setSearchDraft("");
      setSheet("");
      writeParams((next) => {
        Object.values(FILTER_PARAM).forEach((key) => next.delete(key));
        next.set("relations.view", "insights");
        next.set("relations.topic", "review");
      });
    },
  };

  const exportData = async (format: "csv" | "json") => {
    setExporting(true);
    try {
      // 导出总是取一次最新可见记录，不依赖当前视图是否已加载图谱。
      const response = await api<AgentRelationGraph>(`/agent/groups/${groupId}/relations/graph`);
      const names = new Map(response.data.nodes.map((node) => [node.userId, nodeDisplayName(node, node.userId)]));
      const edges = filterEdges(response.data, filters);
      const partial = response.data.meta.relationTruncated;
      const stamp = new Date().toISOString().slice(0, 10);
      if (format === "csv") {
        downloadText(`relations-${groupId}-${stamp}${partial ? "-partial" : ""}.csv`, relationsToCsv(edges, (userId) => names.get(userId) ?? userId, !readOnly), "text/csv;charset=utf-8");
      } else {
        const ids = new Set(edges.flatMap((edge) => [edge.subjectUserId, edge.objectUserId]));
        const nodes = response.data.nodes.filter((node) => ids.has(node.userId));
        downloadText(`relations-${groupId}-${stamp}${partial ? "-partial" : ""}.json`, JSON.stringify({ groupId, exportedAt: new Date().toISOString(), filters, partial, nodes, edges }, null, 2), "application/json");
      }
      if (partial) message.warning(`已达到图谱上限，仅导出最近记录中符合筛选的 ${edges.length} 条`);
      else message.success(`已导出 ${edges.length} 条关系`);
    } catch (error) {
      message.error(`导出失败：${(error as Error).message}`);
    } finally {
      setExporting(false);
    }
  };

  // 面板快捷键：/ 聚焦搜索，N 新增，1–6 切视图；只在面板可见且未在输入时生效。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target)) return;
      const root = rootRef.current;
      if (!root || root.offsetParent === null || hasWorkspaceOverlay()) return;
      if (event.key === "/") {
        event.preventDefault();
        searchRef.current?.focus();
      } else if ((event.key === "n" || event.key === "N") && !readOnly) {
        event.preventDefault();
        openCreate();
      } else if (/^[1-6]$/.test(event.key)) {
        const target = RELATION_VIEWS[Number(event.key) - 1];
        if (target) setView(target.key);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [openCreate, readOnly, setView]);

  const typeOptions = useMemo(() => {
    const counts = new Map((summaryQuery.data?.typeCounts ?? []).map((item) => [item.type, item.count]));
    return Array.from(new Set([...(typesQuery.data ?? []), ...RELATION_TYPE_PRESETS])).map((value) => ({
      value,
      label: <span className="rel-select-type"><span className="rel-type-dot" style={{ background: relationTypeColor(value) }} />{relationTypeLabel(value)}{counts.has(value) ? <span className="rel-legend-count">{counts.get(value)}</span> : null}</span>,
    }));
  }, [typesQuery.data, summaryQuery.data]);

  const filterCount = activeFilterCount(filters);
  const confidenceActive = filters.minConfidence !== null || filters.maxConfidence !== null;
  const graphFiltered = useMemo(() => {
    if (!graph.data) return null;
    // 图谱内的类型由图例控制，成员用于聚焦，其他视图与导出使用完整筛选。
    if (view === "graph" && !filters.type && !filters.source && !confidenceActive && !filters.search) {
      return withAgentContacts(graph.data, groupId);
    }
    const scope = view === "graph" ? { ...filters, type: "", member: "" } : filters;
    const edges = filterEdges(graph.data, scope);
    return edges.length === graph.data.edges.length ? graph.data : { ...graph.data, edges };
  }, [graph.data, groupId, view, filters, confidenceActive]);

  // 成员筛选在图谱里表现为“聚焦该成员”，而不是把其它人藏掉。
  useEffect(() => {
    if (view === "graph" && filters.member) setFocusRequest({ userId: filters.member, nonce: Date.now() });
  }, [view, filters.member]);

  const renderGraphBody = (render: () => React.ReactNode) => {
    if (graph.error) return <QueryErrorAlert error={graph.error} onRetry={graph.reload} />;
    if (!graph.data) return <div className="rg-loading-wrap"><Spin /></div>;
    const { relationTruncated, memberTruncated, receiverUnavailable } = graph.data.meta;
    if (receiverUnavailable) {
      return <Text type="secondary">本群暂无可用的 Telegram 接收 Bot，暂时无法加载群洞悉。</Text>;
    }
    return <>
      {relationTruncated && view !== "graph" && <Text type="warning">仅载入最近 {graph.data.edges.length} 条记录，筛选和统计限于这些记录。</Text>}
      {memberTruncated && <Text type="warning">成员名单已截断，成员资料和 Bot 来往仅覆盖已载入的名单。</Text>}
      <Suspense fallback={<div className="rg-loading-wrap"><Spin /></div>}>{render()}</Suspense>
    </>;
  };

  const viewBody = () => {
    switch (view) {
      case "graph":
        return renderGraphBody(() => graphFiltered && (
          <LazyRelationGraphView
            graph={graphFiltered}
            typeFilter={filters.type}
            readOnly={locked}
            focusRequest={focusRequest}
            onOpenEdge={ctx.openEdge}
            onOpenMember={ctx.openMember}
            onCreateBetween={readOnly ? undefined : (subjectUserId, objectUserId) => openCreate({ subjectUserId, objectUserId })}
          />
        ));
      case "members":
        return renderGraphBody(() => graphFiltered && <LazyMembersView ctx={ctx} graph={graphFiltered} />);
      case "matrix":
        return renderGraphBody(() => graphFiltered && <LazyMatrixView ctx={ctx} graph={graphFiltered} />);
      case "insights":
        return renderGraphBody(() => graphFiltered && <LazyInsightsView ctx={ctx} graph={graphFiltered} />);
      case "bot":
        return <Suspense fallback={<div className="rg-loading-wrap"><Spin /></div>}><LazyBondView ctx={ctx} /></Suspense>;
      default:
        return (
          <RelationTableView
            ctx={ctx}
            rows={listQuery.data?.pageSize === pageSize ? listQuery.data.rows : []}
            total={listQuery.data?.total ?? 0}
            loading={listQuery.loading}
            error={listQuery.error}
            reload={listQuery.reload}
            state={table}
            onStateChange={updateTable}
            hasFilters={filterCount > 0}
            onResetFilters={resetFilters}
          />
        );
    }
  };

  const confidencePopover = (
    <div className="rel-conf-popover">
      <Text strong>置信度范围</Text>
      <Slider
        range
        min={0}
        max={1}
        step={0.05}
        value={[filters.minConfidence ?? 0, filters.maxConfidence ?? 1]}
        tooltip={{ formatter: (value) => `${Math.round(Number(value) * 100)}%` }}
        onChangeComplete={(value) => {
          const [min, max] = value as number[];
          patchFilters({ minConfidence: min > 0 ? min : null, maxConfidence: max < 1 ? max : null });
        }}
      />
      <Space size={4} wrap>
        <Tag.CheckableTag checked={filters.maxConfidence === 0.39 && filters.minConfidence === null} onChange={() => patchFilters({ minConfidence: null, maxConfidence: 0.39 })}>低于 40%</Tag.CheckableTag>
        <Tag.CheckableTag checked={filters.minConfidence === 0.4 && filters.maxConfidence === 0.74} onChange={() => patchFilters({ minConfidence: 0.4, maxConfidence: 0.74 })}>较可信</Tag.CheckableTag>
        <Tag.CheckableTag checked={filters.minConfidence === 0.75 && filters.maxConfidence === null} onChange={() => patchFilters({ minConfidence: 0.75, maxConfidence: null })}>较高 ≥75%</Tag.CheckableTag>
        {confidenceActive && <Button size="small" type="link" onClick={() => patchFilters({ minConfidence: null, maxConfidence: null })}>不限</Button>}
      </Space>
    </div>
  );

  const chips: Array<{ key: keyof RelationFilters | "confidence"; label: React.ReactNode; clear: () => void }> = [];
  if (filters.type) chips.push({ key: "type", label: <><span className="rel-type-dot" style={{ background: relationTypeColor(filters.type) }} />类型：{relationTypeLabel(filters.type)}</>, clear: () => patchFilters({ type: "" }) });
  if (filters.source && !readOnly) chips.push({ key: "source", label: `来源：${RELATION_SOURCE_META[filters.source]?.label ?? filters.source}`, clear: () => patchFilters({ source: "" }) });
  if (filters.member) chips.push({ key: "member", label: `成员：${nameOf(filters.member)}`, clear: () => patchFilters({ member: "" }) });
  if (filters.search) chips.push({ key: "search", label: `搜索：${filters.search}`, clear: () => patchFilters({ search: "" }) });
  if (confidenceActive) chips.push({ key: "confidence", label: `置信度：${Math.round((filters.minConfidence ?? 0) * 100)}%–${Math.round((filters.maxConfidence ?? 1) * 100)}%`, clear: () => patchFilters({ minConfidence: null, maxConfidence: null }) });

  const search = (
    <Input
      ref={searchRef}
      className="rel-search"
      maxLength={24}
      allowClear
      placeholder={phone ? "搜索成员" : "搜索成员昵称或编号（/）"}
      value={searchDraft}
      onChange={(event) => setSearchDraft(event.target.value)}
      onPressEnter={() => patchFilters({ search: searchDraft.trim() })}
      aria-label="搜索成员"
    />
  );
  const selectors = <>
    <Select
      className="rel-type-select"
      value={filters.type}
      onChange={(value) => patchFilters({ type: value })}
      options={[{ value: "", label: "全部类型" }, ...typeOptions]}
      popupMatchSelectWidth={false}
      aria-label="按类型筛选"
    />
    {!readOnly && (
      <Select
        className="rel-source-select"
        value={filters.source}
        onChange={(value) => patchFilters({ source: value })}
        options={[{ value: "", label: "全部来源" }, ...Object.entries(RELATION_SOURCE_META).map(([value, meta]) => ({ value, label: meta.label }))]}
        aria-label="按来源筛选"
      />
    )}
  </>;
  const metrics = showMetrics && summaryQuery.data?.edgeCount !== 0 && <RelationMetrics ctx={ctx} summary={summaryQuery.data} error={summaryQuery.error} />;
  const exportItems = [
    { key: "csv", label: "导出 CSV（按当前筛选）" },
    { key: "json", label: "导出 JSON（含成员节点）" },
  ];
  return (
    <div className="rel" ref={rootRef}>
      {!phone && metrics}
      <section className="rel-card">
        {phone ? <div className="rel-mobile-tools">
          <AgentViews label="查看关系" views={RELATION_VIEWS.map((item) =>
            [item.key, item.key === "bot" ? "与 Bot 的关系" : "关系" + item.label])}
            value={view} onChange={(value) => setView(value as RelationsView)} />
          {!readOnly && view === "table" && <Button type="primary" icon={<PlusOutlined />} disabled={locked} onClick={() => openCreate()}>新增</Button>}
          <Dropdown trigger={["click"]} menu={{ items: [
            ...(!readOnly && view !== "table" && view !== "bot" ? [{ key: "new", label: "新增关系", disabled: locked }] : []),
            ...(showMetrics ? [{ key: "summary", label: "关系统计" }] : []),
            { key: "refresh", label: "刷新关系" }, ...exportItems,
          ], onClick: ({ key }) => {
            if (key === "summary") setSheet(key);
            else if (key === "new") openCreate();
            else if (key === "refresh") refreshAll();
            else void exportData(key as "csv" | "json");
          } }}>
            <Button icon={<MoreOutlined />} aria-label="更多关系操作" loading={exporting} />
          </Dropdown>
          {view === "table" && search}
          {view !== "bot" && <Button className={view === "table" ? "rel-filter-trigger" : undefined}
            aria-label="筛选关系" icon={<FilterOutlined />} onClick={() => setSheet("filter")}>
            筛选{filterCount ? ` · ${filterCount}` : ""}
          </Button>}
          <AgentSheet title={sheet === "summary" ? "关系统计" : "筛选关系"} open={!!sheet} onClose={() => setSheet("")}
            extra={sheet === "filter" && <Button type="primary" onClick={() => setSheet("")}>完成</Button>}>
            {sheet === "summary" ? metrics : <div className="rel-mobile-filter">
              {view !== "table" && search}
              {selectors}
              {confidencePopover}
              {view === "table" && <>
                <Select aria-label="按字段排序" value={table.sort} onChange={(sort) => updateTable({ sort })}
                  options={[{ value: "confidence", label: "置信度" }, { value: "lastSeen", label: "最后见到" },
                    ...(!readOnly ? [{ value: "evidence", label: "证据数" }] : [])]} />
                <Segmented<RelationTableState["order"]> block value={table.order} onChange={(order) => updateTable({ order })}
                  options={[{ value: "desc", label: "降序" }, { value: "asc", label: "升序" }]} />
              </>}
              <Button onClick={resetFilters} disabled={!filterCount}>清除筛选</Button>
            </div>}
          </AgentSheet>
        </div> : <div className="rel-toolbar">
          <div className="rel-toolbar-row">
            <Segmented
              className="rel-view-switch"
              value={view}
              onChange={(value) => setView(value as RelationsView)}
              options={RELATION_VIEWS.map((item, index) => ({
                value: item.key,
                label: <Tooltip title={`${item.hint}（${index + 1}）`}><span className="rel-view-option">{VIEW_ICONS[item.key]}<span className="rel-view-full">{item.label}视图</span><span className="rel-view-short">{item.label}</span></span></Tooltip>,
              }))}
            />
            <div className="rel-toolbar-actions">
              <Tooltip title="刷新"><Button icon={<ReloadOutlined spin={listQuery.refreshing || graph.loading} />} aria-label="刷新" onClick={refreshAll} /></Tooltip>
              <Dropdown
                trigger={["click"]}
                menu={{
                  items: exportItems,
                  onClick: ({ key }) => { void exportData(key as "csv" | "json"); },
                }}
              >
                <Button icon={<DownloadOutlined />} loading={exporting}>导出</Button>
              </Dropdown>
              {!readOnly && (
                <Tooltip title="快捷键 N">
                  <Button type="primary" icon={<PlusOutlined />} disabled={locked} onClick={() => openCreate()}>新增关系边</Button>
                </Tooltip>
              )}
            </div>
          </div>
          <div className="rel-toolbar-filters">
            {search}
            {selectors}
            <Popover content={confidencePopover} trigger="click" placement="bottomLeft">
              <Button icon={<FilterOutlined />} type={confidenceActive ? "primary" : "default"} ghost={confidenceActive}>置信度</Button>
            </Popover>
            <span className="rel-grow" />
            <Text type="secondary" className="rel-small rel-kbd-hint">
              <kbd>/</kbd> 搜索{readOnly ? "" : <> · <kbd>N</kbd> 新增</>} · <kbd>1</kbd>–<kbd>6</kbd> 切视图
            </Text>
          </div>
        </div>}
        {chips.length > 0 && (
          <div className="rel-chips" aria-label="已生效的筛选">
            <Badge count={filterCount} size="small" color="var(--brand)"><FilterOutlined className="rel-chips-icon" /></Badge>
            {chips.map((chip) => (
              <span key={chip.key} className="rel-chip">
                {chip.label}
                <button type="button" className="rel-chip-close" aria-label="移除这个筛选" onClick={chip.clear}><CloseOutlined /></button>
              </span>
            ))}
            <Button type="link" size="small" onClick={resetFilters}>清除全部</Button>
          </div>
        )}
        <div className={`rel-view-body is-${view}`}>{viewBody()}</div>
      </section>
      {!readOnly && (
        <RelationEditorDrawer
          rosterOnly={rosterOnly}
          groupId={groupId}
          mode={editorMode ?? "create"}
          open={editorMode !== null}
          prefill={prefill}
          editing={editing}
          typeOptions={typesQuery.data ?? []}
          nameOf={nameOf}
          onClose={() => { setEditorMode(null); setEditing(null); }}
          onSaved={refreshAll}
        />
      )}
      <EdgeDetailDrawer ctx={ctx} edge={detailEdge} onClose={() => setDetailEdge(null)} />
      <MemberDrawer ctx={ctx} userId={memberId} onClose={() => setMemberId(null)} />
    </div>
  );
}
