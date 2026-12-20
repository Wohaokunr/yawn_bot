import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMock = vi.hoisted(() => vi.fn());
vi.mock("./api", () => ({ api: apiMock }));

import { CommandPalette } from "./command-palette";
import { ADMIN_NAV, GUEST_NAV, selectedNavKey } from "./nav-config";

function renderPalette(searchDirectory = true, platform = "") {
  const onNavigate = vi.fn();
  const onClose = vi.fn();
  render(
    <CommandPalette
      open
      entries={searchDirectory ? ADMIN_NAV : GUEST_NAV}
      searchDirectory={searchDirectory}
      platforms={["qq", "telegram"]}
      platform={platform}
      onClose={onClose}
      onNavigate={onNavigate}
    />,
  );
  return { onNavigate, onClose, input: screen.getByRole("combobox") };
}

beforeEach(() => {
  apiMock.mockReset();
  apiMock.mockResolvedValue({
    data: { groups: [{ id: "10086", name: "摸鱼研究所", platform: "qq" }], users: [] },
    meta: {},
  });
});

describe("CommandPalette", () => {
  it("按关键词过滤页面，回车跳到高亮项", () => {
    const { input, onNavigate, onClose } = renderPalette(false);
    fireEvent.change(input, { target: { value: "访客" } });
    expect(screen.getByText("可查看群聊")).toBeInTheDocument();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onClose).toHaveBeenCalled();
    expect(onNavigate).toHaveBeenCalledWith("/guest");
  });

  it("管理员输入群名时查群，并提供 Agent 工作台、成员与权限与调试台入口", async () => {
    const { input, onNavigate } = renderPalette(true);
    fireEvent.change(input, { target: { value: "摸鱼" } });
    expect(await screen.findByText("摸鱼研究所")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "摸鱼研究所 · 成员与权限" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "摸鱼研究所 · 调试台" })).toBeInTheDocument();
    expect(apiMock).toHaveBeenCalledWith(
      "/directory/search?search=%E6%91%B8%E9%B1%BC",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    // 没有页面匹配“摸鱼”，第一项就是 Agent 工作台
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onNavigate).toHaveBeenCalledWith("/agent/10086?groups.platform=qq");
  });

  it("同名群和用户共享编号时保留 Telegram 身份和键盘操作", async () => {
    const hit = { id: "-1", name: "夜航", platform: "telegram" };
    apiMock.mockResolvedValueOnce({ data: { groups: [hit], users: [hit] } });
    const { input, onNavigate } = renderPalette(true, "telegram");
    fireEvent.change(input, { target: { value: "夜航" } });
    expect(await screen.findByText("执行记录")).toBeInTheDocument();
    expect(screen.queryByText("调试台")).toBeNull();
    expect(apiMock.mock.calls[0][0]).toContain("platform=telegram");
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    expect(onNavigate).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "ArrowRight" });
    expect(screen.getByRole("option", { name: "夜航 · 私聊功能" })).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onNavigate).toHaveBeenCalledWith("/users?user=-1&user.tab=private&users.platform=telegram");
  });

  it("切平台时旧结果立即失效，不能误开上一次搜索", async () => {
    const { input, onNavigate } = renderPalette();
    fireEvent.change(input, { target: { value: "摸鱼" } });
    await screen.findByText("摸鱼研究所");
    apiMock.mockResolvedValueOnce({ data: { groups: [], users: [] } });
    fireEvent.click(screen.getByRole("button", { name: "Telegram" }));
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onNavigate).not.toHaveBeenCalled();
    expect(await screen.findByText("没有匹配的页面、群组或用户")).toBeTruthy();
  });

  it("访客不会触发群组查询", async () => {
    const { input } = renderPalette(false);
    fireEvent.change(input, { target: { value: "摸鱼" } });
    await new Promise((resolve) => setTimeout(resolve, 260));
    expect(apiMock).not.toHaveBeenCalled();
    expect(screen.getByText("没有匹配的页面")).toBeInTheDocument();
  });

  it("方向键循环移动高亮", () => {
    const { input, onNavigate } = renderPalette(true);
    fireEvent.keyDown(input, { key: "ArrowUp" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onNavigate).toHaveBeenCalledWith(ADMIN_NAV[ADMIN_NAV.length - 1].key);
  });
});

describe("selectedNavKey", () => {
  it("Agent 工作台高亮“群组”入口", () => {
    expect(selectedNavKey("/agent/1", "admin")).toBe("/groups");
    expect(selectedNavKey("/groups/1", "admin")).toBe("/groups");
    expect(selectedNavKey("/", "admin")).toBe("/overview");
    expect(selectedNavKey("/", "guest")).toBe("/guest");
  });
});

describe("group search debounce", () => {
  it("清空输入后不再保留群组结果", async () => {
    const { input } = renderPalette(true);
    fireEvent.change(input, { target: { value: "摸鱼" } });
    expect(await screen.findByText("摸鱼研究所")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "" } });
    await waitFor(() => expect(screen.queryByText("摸鱼研究所")).not.toBeInTheDocument());
  });
});
