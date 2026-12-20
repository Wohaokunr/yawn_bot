import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({ api: vi.fn() }));
vi.mock("./api", () => ({ api: state.api }));

import { AgentAuditsPanel } from "./agent-panels/AgentAuditsPanel";
import { WebAuditsPage } from "./audits";

const now = "2026-12-07T08:00:00Z";
const qq = { id: "1", groupId: "12", toolName: "qq_lookup", platform: "qq", result: "success", createdAt: now };
const telegram = { id: "2", groupId: "-1", toolName: "telegram_lookup", platform: "telegram", result: "success", createdAt: now };

function auditQueries(): URLSearchParams[] {
  return state.api.mock.calls.map(([path]) => new URL(path, "https://test")).filter(({ pathname }) => pathname === "/agent/audits").map(({ searchParams }) => searchParams);
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    unobserve() {}
    disconnect() {}
  });
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: true,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })));
  state.api.mockReset();
  state.api.mockImplementation((path: string) => {
    const { pathname, searchParams } = new URL(path, "https://test");
    if (pathname === "/web-audits") {
      return Promise.resolve({
        data: [{ id: "3", action: "PATCH", result: "success", detail: {}, requestId: "web-audit", createdAt: now }],
        meta: { total: 1 },
      });
    }
    const scoped = searchParams.has("groupId");
    const filtered = searchParams.get("platform") === "telegram";
    return Promise.resolve({
      data: scoped ? [qq] : filtered ? [telegram] : [qq, telegram],
      meta: { total: scoped || filtered ? 1 : 21 },
    });
  });
});

describe("群 Agent 审计平台筛选", () => {
  it("不改变默认操作记录；选择群审计后，平台切换保留结果筛选并返回第一页", async () => {
    render(<MemoryRouter><WebAuditsPage /></MemoryRouter>);
    expect(await screen.findByText("web-audit")).toBeInTheDocument();
    expect(auditQueries()).toHaveLength(0);
    expect(screen.queryByRole("combobox", { name: "按群平台筛选" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "群 Agent 审计" }));
    const lookup = await screen.findByText("qq_lookup");
    expect(within(lookup.closest("tr")!).getByText("QQ")).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "按结果筛选" }));
    fireEvent.click(await screen.findByText("失败", { selector: ".ant-select-item-option-content" }));
    await waitFor(() => expect(auditQueries().at(-1)?.get("result")).toBe("failed"));
    fireEvent.click(await screen.findByTitle(/^(下一页|Next Page)$/));
    await waitFor(() => expect(auditQueries().at(-1)?.get("page")).toBe("2"));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "按群平台筛选" }));
    const choices = await screen.findAllByText("Telegram");
    fireEvent.click(choices.at(-1)!);
    await waitFor(() => expect(Object.fromEntries(auditQueries().at(-1)!)).toMatchObject({
      page: "1", result: "failed", platform: "telegram",
    }));
    expect(auditQueries().at(-1)?.has("groupId")).toBe(false);
    const scoped = await screen.findByText("telegram_lookup");
    expect(within(scoped.closest("tr")!).getByText("Telegram")).toBeInTheDocument();
    expect(screen.queryByText("qq_lookup")).not.toBeInTheDocument();
  });

  it("工作台内的单群审计仍然只查原群并显示它的平台", async () => {
    render(<MemoryRouter><AgentAuditsPanel groupId="12" /></MemoryRouter>);
    const lookup = await screen.findByText("qq_lookup");
    expect(within(lookup.closest("tr")!).getByText("QQ")).toBeInTheDocument();
    expect(auditQueries().at(-1)?.get("groupId")).toBe("12");
    expect(auditQueries().at(-1)?.has("platform")).toBe(false);
    expect(screen.queryByRole("combobox", { name: "按群平台筛选" })).not.toBeInTheDocument();
  });
});
