import { App as AntApp } from "antd";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const apiMock = vi.hoisted(() => vi.fn());

vi.mock("../api", () => ({
  api: apiMock,
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
}));
vi.mock("../relation-graph", () => ({
  RelationGraphView: ({ focusRequest }: { focusRequest?: { userId: string } | null }) => <div>graph focus:{focusRequest?.userId ?? "none"}</div>,
}));

import { RelationsPanel } from "../agent-panels/RelationsPanel";

let phone = false;

beforeAll(() => {
  vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-24T10:00:00+08:00"));
  vi.stubGlobal("ResizeObserver", class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  });
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    matches: phone && query.startsWith("(max-width"),
    media: query,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })));
});
afterAll(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const edges = [
  { id: "11", groupId: "100", subjectUserId: "1", objectUserId: "2", type: "好友", sourceKind: "manual", note: "常聊天", confidence: 0.9, evidenceCount: 3, lastSeenAt: "2026-10-22T10:00:00+08:00" },
  { id: "12", groupId: "100", subjectUserId: "2", objectUserId: "1", type: "好友", sourceKind: "auto", note: "", confidence: 0.7, evidenceCount: 1, lastSeenAt: "2026-10-20T10:00:00+08:00" },
  { id: "13", groupId: "100", subjectUserId: "3", objectUserId: "1", type: "对立", sourceKind: "mention", note: "吵过架", confidence: 0.3, evidenceCount: 1, lastSeenAt: "2026-06-01T10:00:00+08:00" },
];
const nodes = [
  { userId: "1", nickname: "阿一", groupNickname: null, role: "owner", linked: true, degree: 3 },
  { userId: "2", nickname: "小二", groupNickname: null, role: "member", linked: true, degree: 2 },
  { userId: "3", nickname: "张三", groupNickname: null, role: "member", linked: true, degree: 1 },
];
const names: Record<string, string> = { 1: "阿一", 2: "小二", 3: "张三" };

function envelope<T>(data: T, meta: Record<string, unknown> = {}) {
  return Promise.resolve({ data, meta });
}

beforeEach(() => {
  phone = false;
  apiMock.mockReset();
  apiMock.mockImplementation((path: string, init?: RequestInit) => {
    if (path.includes("/relations?")) {
      return envelope(edges.map((edge) => ({ ...edge, subjectName: names[edge.subjectUserId], objectName: names[edge.objectUserId], mutual: edge.type === "好友" })), { total: edges.length });
    }
    if (path.endsWith("/relations/summary")) {
      return envelope({
        edgeCount: 3, linkedMemberCount: 3, typeCounts: [{ type: "好友", count: 2 }, { type: "对立", count: 1 }], lastSeenAt: "2026-10-22T10:00:00+08:00",
        avgConfidence: 0.63, mutualEdgeCount: 2, mentionEdgeCount: 0, mutualMentionCount: 0, reviewCount: 1, freshEdgeCount: 2, staleEdgeCount: 1, lowConfidenceCount: 1,
        sourceCounts: [{ source: "manual", count: 1 }, { source: "auto", count: 1 }, { source: "mention", count: 1 }],
      });
    }
    if (path.endsWith("/relations/types")) return envelope(["好友", "对立"]);
    if (path.endsWith("/relations/graph")) return envelope({
      nodes, edges, meta: { relationTruncated: false, memberTruncated: false },
      agents: [{
        botId: "9", name: "小眠", place: "我和群友已有一来一回的交流",
        interactionMembers: { callers: 1, recipients: 1, exchanged: 1, regular: 0, recent: 1 },
        contacts: [{ userId: "1", name: "阿一", stage: "friend", stageLabel: "朋友", label: "常聊读书", lastInteractionAt: null }],
      }],
      background: { text: "周五有读书会", updatedAt: null },
    });
    if (path.includes("/memories?subjectUserId=1&portraitOnly=true&pageSize=3")) return envelope([
      { id: "p", subjectUserId: "1", type: "profile", content: "喜欢科幻小说" },
      { id: "b", subjectUserId: "1", type: "bond", content: "经历原文仅在详情" },
    ]);
    if (path.endsWith("/relations/batch-delete")) {
      const body = JSON.parse(String(init?.body)) as { ids: string[] };
      return envelope({ deleted: body.ids.length, missing: 0 });
    }
    throw new Error(`unexpected api path: ${path}`);
  });
});

function renderPanel(url = "/agent/100?tab=relations", readOnly = false, defaultView?: "insights") {
  return render(
    <AntApp>
      <MemoryRouter initialEntries={[url]}>
        <RelationsPanel groupId="100" readOnly={readOnly} defaultView={defaultView} />
      </MemoryRouter>
    </AntApp>,
  );
}

const listCalls = () => apiMock.mock.calls.map(([path]) => String(path)).filter((path) => path.includes("/relations?"));

describe("RelationsPanel 2.0", () => {
  it("指标条展示摘要并可点类型筛选列表", async () => {
    renderPanel();
    expect(await screen.findByText("常聊天")).toBeInTheDocument();
    expect(screen.queryByText("67%")).toBeNull();
    expect(screen.getByText("暂无提及数据")).toBeInTheDocument();
    expect(screen.getByText("待复核")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^对立\s*1$/ }));
    await waitFor(() => expect(listCalls().some((path) => path.includes("type=%E5%AF%B9%E7%AB%8B"))).toBe(true));
    expect(screen.getByText("清除全部")).toBeInTheDocument();
  });

  it("点击列头按服务端字段排序", async () => {
    renderPanel();
    await screen.findByText("常聊天");
    fireEvent.click(screen.getAllByText("最后见到")[0]);
    await waitFor(() => expect(listCalls().some((path) => path.includes("sort=lastSeen") && path.includes("order=asc"))).toBe(true));
  });

  it("手机翻页时保留筛选面板选中的排序，转屏后仍能读到原记录", async () => {
    phone = true;
    const route = apiMock.getMockImplementation()!;
    apiMock.mockImplementation((path: string) => path.includes("/relations?")
      ? envelope(edges, { total: 28 }) : route(path));
    const panel = () => <AntApp><MemoryRouter><RelationsPanel groupId="100" /></MemoryRouter></AntApp>;
    const { container, rerender } = render(panel());
    await screen.findByText(/常聊天/);
    fireEvent.click(screen.getByRole("button", { name: "筛选关系" }));
    fireEvent.mouseDown(await screen.findByLabelText("按字段排序"));
    fireEvent.click(await screen.findByText("最后见到"));
    fireEvent.click(screen.getByText("升序"));
    fireEvent.click(screen.getByRole("button", { name: /完\s*成/ }));
    const last = () => new URLSearchParams(listCalls().at(-1)?.split("?")[1]);
    for (let page = 2; page <= 6; page++) {
      fireEvent.click(container.querySelector(".ant-pagination-next")!);
      await waitFor(() => expect(last().get("page")).toBe(String(page)));
    }
    expect(Object.fromEntries(last())).toMatchObject({ order: "asc", sort: "lastSeen", pageSize: "5" });
    phone = false;
    rerender(panel());
    await waitFor(() => expect(Object.fromEntries(last())).toMatchObject({ page: "2", pageSize: "20" }));
    phone = true;
    rerender(panel());
    await waitFor(() => expect(Object.fromEntries(last())).toMatchObject({ page: "6", pageSize: "5" }));
  });

  it("勾选后批量删除走批量接口", async () => {
    renderPanel();
    await screen.findByText("常聊天");
    const table = document.querySelector(".rel-table") as HTMLElement;
    const selectAll = within(table).getAllByRole("checkbox")[0];
    fireEvent.click(selectAll);
    fireEvent.click(await screen.findByRole("button", { name: /批量删除/ }));
    const confirm = await screen.findByRole("button", { name: /^确\s?定$|^OK$/ });
    fireEvent.click(confirm);
    await waitFor(() => {
      const call = apiMock.mock.calls.find(([path]) => String(path).endsWith("/relations/batch-delete"));
      expect(call).toBeTruthy();
      expect(JSON.parse(String((call![1] as RequestInit).body))).toEqual({ ids: ["11", "12", "13"] });
    });
  });

  it("成员视图按需拉取图谱并展示成员卡片", async () => {
    renderPanel("/agent/100?tab=relations&relations.view=members");
    expect(await screen.findByRole("button", { name: "阿一，3 条关系" })).toBeInTheDocument();
    expect(apiMock.mock.calls.some(([path]) => String(path).endsWith("/relations/graph"))).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "阿一，3 条关系" }));
    expect(await screen.findByText("阿一 · 关系档案")).toBeInTheDocument();
    expect(await screen.findByText("喜欢科幻小说")).toBeInTheDocument();
    expect(screen.getByText("与 小眠 的来往")).toBeInTheDocument();
    expect(screen.queryByText("经历原文仅在详情")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /列表只看 TA/ }));
    expect(await screen.findByText("常聊天")).toBeInTheDocument();
    await waitFor(() => expect(listCalls().at(-1)).toContain("member=1"));
  });

  it("洞察不把历史镜像当作提及或重复计入待复核", async () => {
    renderPanel("/agent/100?tab=relations&relations.view=insights");
    expect(await screen.findByText("成员提及")).toBeInTheDocument();
    expect(screen.getByText("长期未见 1")).toBeInTheDocument();
    expect(screen.getByText("低置信 1")).toBeInTheDocument();
    expect(screen.getByText("待查 1")).toBeInTheDocument();
    expect(screen.getByText("2 对")).toBeInTheDocument();
    expect(screen.getByText("最后记录时间")).toBeInTheDocument();
    expect(screen.queryByText("健康分")).toBeNull();
    expect(screen.getByLabelText("Bot 互动人数")).toHaveTextContent("近 14 天互动 1 人");
  });

  it("群近况与 Bot 往来可以直接定位到图中", async () => {
    renderPanel("/agent/100?tab=relations&relations.view=insights&relations.member=1");
    expect(await screen.findByText("周五有读书会")).toBeInTheDocument();
    expect(screen.getByText("我和群友已有一来一回的交流")).toBeInTheDocument();
    expect(screen.queryByLabelText("关系概况")).toBeNull();
    expect(listCalls()).toHaveLength(0);
    expect(apiMock.mock.calls.some(([path]) => String(path).endsWith("/relations/summary"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "在全图查看" }));
    expect(await screen.findByText("graph focus:agent:0")).toBeInTheDocument();
  });

  it("全群待复核会清除列表筛选，低置信且长期未见只出现一次", async () => {
    renderPanel("/agent/100?tab=relations&relations.type=好友");
    fireEvent.click(await screen.findByRole("button", { name: /待复核/ }));
    expect(await screen.findByText("待查 1")).toBeInTheDocument();
    const queue = document.querySelector(".rel-queue-panel") as HTMLElement;
    expect(within(queue).getAllByLabelText("选择这条关系")).toHaveLength(1);
    fireEvent.click(within(queue).getByRole("button", { name: /张三.*对立.*阿一/ }));
    expect(await screen.findByText("关系详情")).toBeInTheDocument();
  });

  it("截断时仍可复核已载入的记录，不展示整体网络指标", async () => {
    const fetch = apiMock.getMockImplementation()!;
    apiMock.mockImplementation((path: string, options?: RequestInit) => path.endsWith("/relations/graph")
      ? envelope({ edges, nodes, meta: { relationTruncated: true, memberTruncated: false } })
      : fetch(path, options));
    renderPanel("/agent/100?tab=relations&relations.view=insights");
    expect(await screen.findByText(/关系记录不完整/)).toBeInTheDocument();
    expect(screen.queryByText("连接密度")).toBeNull();
    expect(screen.getByText("待查 1")).toBeInTheDocument();
  });

  it("洞察搜索同时过滤成员关系和 Bot 来往，保留群背景", async () => {
    renderPanel("/agent/100?tab=relations&relations.view=insights&relations.q=未知成员");
    expect(await screen.findByText("暂无符合条件的成员间关系")).toBeInTheDocument();
    expect(screen.getByText("周五有读书会")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /阿一 朋友/ })).toBeNull();
    fireEvent.click(screen.getByText("清除全部"));
    expect(await screen.findByRole("button", { name: /阿一 朋友/ })).toBeInTheDocument();
    expect(listCalls()).toHaveLength(0);
  });

  it("只读洞悉可以看相处概况，不查看群摘要、个人画像和经历详情", async () => {
    renderPanel("/me/groups/100?tab=relations", true, "insights");
    fireEvent.click(await screen.findByRole("button", { name: /阿一 朋友/ }));
    expect(await screen.findByText("常聊读书")).toBeInTheDocument();
    expect(screen.queryByLabelText("Bot 互动人数")).toBeNull();
    expect(screen.queryByText("周五有读书会")).toBeNull();
    expect(screen.queryByText("查看相处细节与共同经历")).toBeNull();
    expect(apiMock.mock.calls.every(([path]) => !/memories|bonds/.test(String(path)))).toBe(true);
  });

  it("URL 里的成员筛选在图谱里变成聚焦请求", async () => {
    renderPanel("/agent/100?tab=relations&relations.view=graph&relations.member=3");
    expect(await screen.findByText("graph focus:3")).toBeInTheDocument();
  });
});
