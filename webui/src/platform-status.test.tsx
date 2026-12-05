import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import PlatformStatusPage from "./platform-status";

const snapshot = (platforms: unknown[]) => Response.json({ data: { platforms }, meta: {} });

describe("platform connection status", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows a pending read, online accounts/modes and enabled-but-offline platforms", async () => {
    let resolve!: (response: Response) => void;
    const fetch = vi.fn().mockImplementation(() => new Promise<Response>((done) => { resolve = done; }));
    vi.stubGlobal("fetch", fetch);
    render(<PlatformStatusPage />);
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
  });

  it("does not reveal request diagnostics; refreshing retries and handles an empty snapshot", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ error: { message: "secret endpoint and credentials" } }, { status: 500 }))
      .mockResolvedValueOnce(snapshot([]));
    vi.stubGlobal("fetch", fetch);
    render(<PlatformStatusPage />);
    expect(await screen.findByText("未能读取平台状态，请刷新重试。")).toBeInTheDocument();
    expect(screen.queryByText(/credentials/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    expect(await screen.findByText("暂无平台状态")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("displays no raw adapter errors or invalid account identifiers", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(snapshot([
      { platform: "qq", enabled: false, online: true, bots: [
        { account: "12345678", mode: "reverse_ws" }, { account: "https://secret.invalid", mode: "unknown" },
      ], lastError: "token=secret" },
    ])));
    render(<PlatformStatusPage />);
    expect(await screen.findByText("平台配置：未启用")).toBeInTheDocument();
    expect(screen.getByText("QQ 号：12345678 · 连接方式：反向 WebSocket")).toBeInTheDocument();
    expect(screen.getByText("QQ 号：未知 · 连接方式：未知")).toBeInTheDocument();
    expect(screen.getByText("最近连接出现异常，请检查平台运行状态。")).toBeInTheDocument();
    expect(screen.queryByText(/secret/)).not.toBeInTheDocument();
  });
});
