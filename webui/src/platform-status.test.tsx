import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { Workspace } from "./workspace";
import PlatformStatusPage from "./platform-status";

const snapshot = (platforms: unknown[]) => Response.json({ data: { platforms }, meta: {} });

describe("platform connection status", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows a pending read, online accounts/modes and enabled-but-offline platforms", async () => {
    let resolve!: (response: Response) => void;
    const fetch = vi.fn().mockImplementation(() => new Promise<Response>((done) => { resolve = done; }));
    vi.stubGlobal("fetch", fetch);
    render(<MemoryRouter><PlatformStatusPage /></MemoryRouter>);
    expect(screen.getByRole("status")).toHaveTextContent("正在读取平台状态");
    expect(fetch).toHaveBeenCalledWith("/webui/api/v1/platform-status", expect.objectContaining({ credentials: "same-origin" }));
    expect(fetch.mock.calls[0][1].method ?? "GET").toBe("GET");

    resolve(snapshot([
      { platform: "qq", enabled: true, online: false, bots: [], lastError: null },
      { platform: "telegram", enabled: true, online: true, bots: [
        { account: "example_bot", mode: "polling" },
        { account: "", mode: "webhook" },
      ], lastError: null },
    ]));
    expect(await screen.findByText("Telegram")).toBeInTheDocument();
    expect(screen.getByText("离线")).toBeInTheDocument();
    expect(screen.getByText("在线")).toBeInTheDocument();
    expect(screen.getAllByText("平台配置：已启用")).toHaveLength(2);
    expect(screen.getByText("当前没有已连接的 Bot。")).toBeInTheDocument();
    const rows = within(screen.getByRole("list")).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("Telegram 用户名：example_bot · 连接方式：长轮询");
    expect(rows[1]).toHaveTextContent("Telegram 用户名：未知 · 连接方式：Webhook");
    expect(screen.queryByText(/最近一次连接异常/)).not.toBeInTheDocument();
  });

  it("does not reveal request diagnostics; refreshing retries and handles an empty snapshot", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ error: { message: "secret endpoint and credentials" } }, { status: 500 }))
      .mockResolvedValueOnce(snapshot([]));
    vi.stubGlobal("fetch", fetch);
    render(<MemoryRouter><PlatformStatusPage /></MemoryRouter>);
    expect(await screen.findByText("未能读取平台状态，请刷新重试。")).toBeInTheDocument();
    expect(screen.queryByText(/credentials/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    expect(await screen.findByText("暂无平台状态")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["transport_error", "网络连接失败"],
    ["credentials_rejected", "Telegram 拒绝了连接凭据"],
    ["polling_conflict", "长轮询请求发生冲突"],
    ["upstream_error", "Telegram 服务返回异常"],
  ])("describes %s as historical without marking the bot offline", async (lastError, label) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(snapshot([
      { platform: "telegram", enabled: true, online: true,
        bots: [{ account: "sample_bot", mode: "polling" }], lastError },
    ])));
    render(<MemoryRouter><PlatformStatusPage /></MemoryRouter>);
    expect(await screen.findByText(`最近一次连接异常：${label}`)).toBeInTheDocument();
    expect(screen.getByText(/不代表连接现在仍有故障/)).toBeInTheDocument();
    expect(screen.getByText("在线")).toBeInTheDocument();
  });

  it("keeps startup hints with the matching bot and distinguishes failed, skipped and unknown checks", async () => {
    const pairs = [
      ["disabled", "admin"], ["enabled", "not_admin"], ["unknown", "not_configured"], ["unknown", "unknown"],
    ];
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(snapshot([
      { platform: "telegram", enabled: true, online: true, bots: pairs.map(([privacyMode, groupAdmin], i) => (
        { account: `sample_bot${i}`, mode: "polling", privacyMode, groupAdmin }
      )), lastError: null },
    ])));
    render(<MemoryRouter><PlatformStatusPage /></MemoryRouter>);
    const rows = await screen.findAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("启动自检（非实时）");
    expect(rows[0]).toHaveTextContent("隐私模式已关闭。");
    expect(rows[0]).toHaveTextContent("Bot 是目标群的管理员。");
    expect(rows[1]).toHaveTextContent("请在 BotFather 中关闭隐私模式");
    expect(rows[1]).toHaveTextContent("Bot 不是目标群的管理员");
    expect(rows[2]).toHaveTextContent("未能确认隐私模式");
    expect(rows[2]).toHaveTextContent("已跳过管理员检查");
    expect(rows[3]).toHaveTextContent("未能确认 Bot 在目标群中的管理员身份");
  });

  it("omits raw diagnostic values and never renders Telegram self-checks for QQ", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(snapshot([
      { platform: "qq", enabled: true, online: true, bots: [
        { account: "12345", mode: "unknown", privacyMode: "disabled", groupAdmin: "admin" },
      ], lastError: null },
      { platform: "telegram", enabled: true, online: true, bots: [
        { account: "sample_bot", mode: "polling", privacyMode: "private-token", groupAdmin: "-12345678901" },
      ], lastError: null },
    ])));
    render(<MemoryRouter><PlatformStatusPage /></MemoryRouter>);
    expect(await screen.findByText(/Telegram 用户名：sample_bot/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/启动自检|private-token|-12345678901/);
  });

  it("keeps a QQ-only console scoped without fetching Telegram settings", async () => {
    const fetch = vi.fn().mockResolvedValue(snapshot([
      { platform: "qq", enabled: true, online: true, bots: [], lastError: null },
      { platform: "telegram", enabled: false, online: false, bots: [], lastError: null },
    ]));
    vi.stubGlobal("fetch", fetch);
    render(<MemoryRouter initialEntries={["/platform-status?platform=telegram"]}>
      <Workspace.Provider value={{ platforms: ["qq"] }}><PlatformStatusPage /></Workspace.Provider>
    </MemoryRouter>);
    expect(await screen.findByText("QQ")).toBeVisible();
    expect(screen.queryByText("Telegram")).toBeNull();
    expect(screen.queryByRole("button", { name: "打开单 Bot 设置" })).toBeNull();
    expect(screen.getByText(/群组管理/)).toHaveAttribute("href", "/groups?groups.platform=qq");
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("shows additional registered adapters without exposing unspecialized bot IDs", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(snapshot([
      { platform: "qq", enabled: true, online: true, bots: [], lastError: null },
      { platform: "Other", enabled: true, online: true, bots: [{ account: "private-token", mode: "unknown" }], lastError: null },
    ])));
    render(<MemoryRouter><Workspace.Provider value={{ platforms: ["qq"] }}>
      <PlatformStatusPage />
    </Workspace.Provider></MemoryRouter>);
    expect(await screen.findByText("Other")).toBeVisible();
    expect(screen.getByText("已连接的 Bot 1")).toBeVisible();
    expect(document.body).not.toHaveTextContent("private-token");
  });

  it("never renders unrecognized Telegram diagnostics", async () => {
    const lastError = "https://example.invalid/bot123:private-token/getUpdates";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(snapshot([
      { platform: "telegram", enabled: true, online: false, bots: [], lastError },
    ])));
    render(<MemoryRouter><PlatformStatusPage /></MemoryRouter>);
    expect(await screen.findByText("最近一次连接异常：未识别的连接异常")).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("private-token");
  });

  it("displays no raw adapter errors or invalid account identifiers", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(snapshot([
      { platform: "qq", enabled: false, online: true, bots: [
        { account: "12345678", mode: "reverse_ws" }, { account: "https://secret.invalid", mode: "unknown" },
      ], lastError: "token=secret" },
    ])));
    render(<MemoryRouter><PlatformStatusPage /></MemoryRouter>);
    expect(await screen.findByText("平台配置：未启用")).toBeInTheDocument();
    expect(screen.getByText("QQ 号：12345678 · 连接方式：反向 WebSocket")).toBeInTheDocument();
    expect(screen.getByText("QQ 号：未知 · 连接方式：未知")).toBeInTheDocument();
    expect(screen.getByText("最近连接出现异常，请检查平台运行状态。")).toBeInTheDocument();
    expect(screen.queryByText(/secret/)).not.toBeInTheDocument();
  });
});
