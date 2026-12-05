import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setCsrfToken } from "./api";
import TelegramSettings from "./telegram-settings";

const url = "/webui/api/v1/telegram-settings";
const defaults = { version: "v1", mode: "polling", webhookAvailable: true, editable: true, blockedReason: null, tokenConfigured: true,
  proxyConfigured: true, pendingRestart: false, restartSupported: false };
const response = (overrides = {}) => Response.json({ data: { ...defaults, ...overrides }, meta: {} });
const failure = (status: number) => Response.json({ error: { message: "server echoed sensitive-example.invalid" } }, { status });
const button = (name: string) => screen.getByRole("button", { name });
function open(): void {
  render(<TelegramSettings />);
  fireEvent.click(button("打开单 Bot 设置"));
}

describe("single bot connection settings", () => {
  afterEach(() => { setCsrfToken(""); vi.unstubAllGlobals(); });

  it("loads only on demand; updates only a nonblank secret through the CSRF API", async () => {
    const mock = vi.fn().mockResolvedValueOnce(response()).mockResolvedValueOnce(response({ version: "v2", pendingRestart: true }));
    vi.stubGlobal("fetch", mock);
    setCsrfToken("test-csrf");
    render(<TelegramSettings />);
    expect(mock).not.toHaveBeenCalled();
    fireEvent.click(button("打开单 Bot 设置"));
    const token = await screen.findByLabelText("新 Bot Token");
    const proxy = screen.getByLabelText("新代理地址");
    expect(mock.mock.calls[0][0]).toBe(url);
    expect(token).toHaveAttribute("type", "password");
    expect(proxy).toHaveAttribute("type", "password");
    expect(token).toHaveValue("");
    expect(proxy).toHaveValue("");
    expect(button("保存连接设置")).toBeDisabled();
    fireEvent.change(proxy, { target: { value: "https://sensitive-example.invalid" } });
    expect(button("停用单 Bot")).toBeDisabled();
    fireEvent.click(button("保存连接设置"));
    expect(await screen.findByText("配置待重启")).toBeInTheDocument();
    expect(screen.getByText(/在服务器上手动重启/)).toBeInTheDocument();
    expect(mock.mock.calls[1][0]).toBe(url);
    const req = mock.mock.calls[1][1] as RequestInit;
    expect(req.method).toBe("PATCH");
    expect(new Headers(req.headers).get("X-CSRF-Token")).toBe("test-csrf");
    expect(JSON.parse(req.body as string)).toEqual({ version: "v1", proxy: "https://sensitive-example.invalid" });
    expect(proxy).toHaveValue("");
    expect(document.body.innerHTML).not.toContain("sensitive-example.invalid");
    expect(mock).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["停用单 Bot", "确认停用", "disable"], ["清除代理", "确认清除", "clearProxy"],
  ])("requires separate confirmation before %s without touching the other setting", async (action, confirm, field) => {
    const mock = vi.fn().mockResolvedValueOnce(response())
      .mockResolvedValueOnce(response({ pendingRestart: true, restartSupported: true }));
    vi.stubGlobal("fetch", mock);
    open();
    await screen.findByRole("button", { name: action });
    fireEvent.click(button(action));
    fireEvent.click(button("取消"));
    expect(mock).toHaveBeenCalledTimes(1);
    fireEvent.click(button(action));
    expect(mock).toHaveBeenCalledTimes(1);
    fireEvent.click(button(confirm));
    expect(await screen.findByText(/环境配置.*此处不会自动重启/)).toBeInTheDocument();
    expect(JSON.parse(mock.mock.calls[1][1].body)).toEqual({ version: "v1", [field]: true });
    expect(mock.mock.calls.map(([path]) => path)).toEqual([url, url]);
  });

  it.each([["override", /受外部配置覆盖/], ["multi_bot", /机器人列表配置/]] as const)(
    "does not expose write controls for a %s source", async (blockedReason, expected) => {
      const mock = vi.fn().mockResolvedValueOnce(response({ editable: false, blockedReason }));
      vi.stubGlobal("fetch", mock);
      open();
      expect(await screen.findByText(expected)).toBeInTheDocument();
      expect(screen.queryByLabelText("新 Bot Token")).not.toBeInTheDocument();
      expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "停用单 Bot" })).not.toBeInTheDocument();
      expect(mock).toHaveBeenCalledTimes(1);
    },
  );

  it("requires a fresh version after conflict, clears the draft and never shows server text", async () => {
    const mock = vi.fn().mockResolvedValueOnce(response()).mockResolvedValueOnce(failure(409))
      .mockResolvedValueOnce(response({ version: "v2" })).mockResolvedValueOnce(response({ version: "v3" }));
    vi.stubGlobal("fetch", mock);
    open();
    fireEvent.change(await screen.findByLabelText("新 Bot Token"), { target: { value: "123:old-secret" } });
    fireEvent.click(button("保存连接设置"));
    expect(await screen.findByText(/当前配置已变更/)).toBeInTheDocument();
    expect(button("保存连接设置")).toBeDisabled();
    expect(screen.getByLabelText("新 Bot Token")).toHaveValue("");
    expect(document.body.innerHTML).not.toMatch(/old-secret|sensitive-example/);
    fireEvent.click(button("重新读取设置"));
    fireEvent.change(await screen.findByLabelText("新 Bot Token"), { target: { value: "123:new-value" } });
    fireEvent.click(button("保存连接设置"));
    expect(await screen.findByText(/配置已保存/)).toBeInTheDocument();
    expect(JSON.parse(mock.mock.calls[3][1].body)).toEqual({ version: "v2", token: "123:new-value" });
  });

  it.each([
    ["polling", "webhook"], ["webhook", "polling"],
  ])("saves only the edited mode from %s to %s, without a URL or restart request", async (from, to) => {
    const mock = vi.fn().mockResolvedValueOnce(response({ mode: from, webhookUrl: "https://sensitive-example.invalid/key" }))
      .mockResolvedValueOnce(response({ mode: to, pendingRestart: true }));
    vi.stubGlobal("fetch", mock);
    open();
    const selector = await screen.findByRole("combobox", { name: "重启后使用的连接模式" });
    expect(selector).toHaveValue(from);
    expect(button("保存连接设置")).toBeDisabled();
    fireEvent.change(selector, { target: { value: to } });
    expect(button("停用单 Bot")).toBeDisabled();
    fireEvent.click(button("保存连接设置"));
    expect(await screen.findByText("配置待重启")).toBeInTheDocument();
    expect(selector).toHaveValue(to);
    expect(button("保存连接设置")).toBeDisabled();
    expect(mock.mock.calls.map(([path]) => path)).toEqual([url, url]);
    expect(JSON.parse(mock.mock.calls[1][1].body)).toEqual({ version: "v1", mode: to });
    expect(document.body.innerHTML).not.toContain("sensitive-example");
  });

  it("blocks switching to webhook without deployment prerequisites; polling is still selectable", async () => {
    const mock = vi.fn().mockResolvedValue(response({ webhookAvailable: false }));
    vi.stubGlobal("fetch", mock);
    open();
    const selector = await screen.findByRole("combobox");
    expect(screen.getByRole("option", { name: "Webhook" })).toBeDisabled();
    expect(screen.getByRole("option", { name: "长轮询" })).not.toBeDisabled();
    expect(screen.getByText(/请先在部署端准备/)).toBeInTheDocument();
    fireEvent.change(selector, { target: { value: "webhook" } });
    expect(button("保存连接设置")).toBeDisabled();
    expect(mock).toHaveBeenCalledTimes(1);
  });

  it("enables webhook with a new token in the same request and rechecks if the draft is cleared", async () => {
    const mock = vi.fn().mockResolvedValueOnce(response({ tokenConfigured: false }))
      .mockResolvedValueOnce(response({ mode: "webhook", pendingRestart: true }));
    vi.stubGlobal("fetch", mock);
    open();
    const selector = await screen.findByRole("combobox");
    const input = screen.getByLabelText("新 Bot Token");
    fireEvent.change(input, { target: { value: "invalid" } });
    expect(screen.getByRole("option", { name: "Webhook" })).toBeDisabled();
    fireEvent.change(input, { target: { value: "123:example" } });
    fireEvent.change(selector, { target: { value: "webhook" } });
    fireEvent.change(input, { target: { value: "" } });
    expect(button("保存连接设置")).toBeDisabled();
    fireEvent.change(input, { target: { value: "123:example" } });
    fireEvent.click(button("保存连接设置"));
    expect(await screen.findByText("配置待重启")).toBeInTheDocument();
    expect(input).toHaveValue("");
    expect(mock.mock.calls.map(([path]) => path)).toEqual([url, url]);
    expect(JSON.parse(mock.mock.calls[1][1].body)).toEqual({ version: "v1", token: "123:example", mode: "webhook" });
  });

  it("can retry a failed read without disclosing diagnostics", async () => {
    const mock = vi.fn().mockResolvedValueOnce(failure(500)).mockResolvedValueOnce(response({ tokenConfigured: false, proxyConfigured: false }));
    vi.stubGlobal("fetch", mock);
    open();
    expect(await screen.findByText("未能读取 Telegram 设置。")).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain("sensitive-example");
    fireEvent.click(button("重新读取设置"));
    expect(await screen.findByRole("button", { name: "停用单 Bot" })).toBeDisabled();
    expect(button("清除代理")).toBeDisabled();
  });
});
