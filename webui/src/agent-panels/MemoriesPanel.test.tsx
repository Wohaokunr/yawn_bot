import { App as AntApp } from "antd";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

class ResizeObserverMock {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

const apiMock = vi.hoisted(() => vi.fn());
vi.mock("../api", () => ({ api: apiMock, ApiError: Error }));

import { MemoriesPanel } from "./MemoriesPanel";

const MEMBER_ID = "-9007199254740993";

beforeAll(() => {
  vi.stubGlobal("ResizeObserver", ResizeObserverMock);
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false,
    media: "",
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })));
});

afterAll(() => vi.unstubAllGlobals());
beforeEach(() => apiMock.mockReset());

function renderMemoryPanel(readOnly = false): void {
  render(<MemoryRouter><AntApp><MemoriesPanel groupId="123" readOnly={readOnly} /></AntApp></MemoryRouter>);
}

describe("group memory member identity", () => {
  it("selects an existing Telegram roster member and sends the canonical ID as a string", async () => {
    apiMock.mockImplementation((path?: string, init?: RequestInit) => {
      if (typeof path !== "string") return Promise.resolve({ data: [], meta: {} });
      if (init?.method === "POST") return Promise.resolve({ data: {}, meta: {} });
      if (path.includes("/memories/status")) {
        return Promise.resolve({ data: { runtimeEnabled: true, countsByType: {} }, meta: {} });
      }
      if (path.startsWith("/groups/123/members?")) {
        return Promise.resolve({
          data: [{ userId: MEMBER_ID, nickname: "本群 Telegram 成员", active: true, role: "member" }],
          meta: { total: 1 },
        });
      }
      return Promise.resolve({ data: [], meta: { total: 0, platform: "telegram" } });
    });

    renderMemoryPanel();
    await screen.findByText("Telegram");
    fireEvent.click(screen.getByRole("button", { name: "新增记忆" }));
    const selector = await screen.findByRole("combobox", { name: "归属 Telegram 成员" });
    expect(screen.queryByText("归属成员 QQ（画像类填写）")).not.toBeInTheDocument();
    fireEvent.mouseDown(selector);
    fireEvent.click(await screen.findByText("本群 Telegram 成员"));
    fireEvent.change(screen.getByLabelText("Key（同类型下唯一）"), { target: { value: "nickname" } });
    fireEvent.change(screen.getByLabelText("内容"), { target: { value: "旧档案整理" } });
    fireEvent.click(screen.getByRole("button", { name: /^新\s*增$/ }));

    await waitFor(() => {
      const post = apiMock.mock.calls.find(([, options]) => options?.method === "POST");
      expect(post?.[0]).toBe("/agent/groups/123/memories");
      expect(JSON.parse(post?.[1].body as string).subjectUserId).toBe(MEMBER_ID);
    });
  });

  it("filters the current group by memory type without offering other platforms", async () => {
    apiMock.mockImplementation((path?: string) => Promise.resolve(path?.endsWith("/status")
      ? { data: { runtimeEnabled: true, countsByType: {} }, meta: {} }
      : { data: [], meta: { total: 0, platform: "telegram" } }));
    renderMemoryPanel();
    await screen.findByText("Telegram");
    expect(screen.queryByRole("combobox", { name: "记忆平台" })).not.toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "记忆类型" }));
    fireEvent.click(await screen.findByText("核心记忆"));
    await waitFor(() => expect(apiMock.mock.calls.some(([path]) => String(path).includes("/agent/groups/123/memories?page=1") && String(path).endsWith("&type=core"))).toBe(true));
  });

  it("retains the visitor view without a member picker or platform tag", async () => {
    apiMock.mockResolvedValue({ data: [], meta: { total: 0, platform: "telegram" } });
    renderMemoryPanel(true);
    await screen.findByText("暂无记忆");
    expect(screen.queryByText("Telegram")).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "记忆平台" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "新增记忆" })).not.toBeInTheDocument();
    expect(apiMock.mock.calls.every(([path]) => String(path).startsWith("/agent/groups/123/memories?"))).toBe(true);
  });
});
