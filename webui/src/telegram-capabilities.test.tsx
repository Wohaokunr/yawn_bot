import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import TelegramCapabilities from "./telegram-capabilities";

const DOCUMENTS = "YAWN_TELEGRAM_PRIVATE_PILOT_DOCUMENTS";
const EXECUTION = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_EXECUTION";
const SANDBOX_TOOLS = "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS";
const DEEPSEEK_DOCUMENTS = "DEEPSEEK_TELEGRAM_DOCUMENTS";
const SECRETS = "TELEGRAM_BOT_TOKEN";
const snapshot = (enabled = false, execution = false, deepseekDocuments = false) => Response.json({
  data: {
    version: "v1",
    pendingRestart: enabled,
    entries: [
      { key: EXECUTION, value: execution ? "1" : "0", defaultValue: "0", secret: false },
      { key: SANDBOX_TOOLS, value: "0", defaultValue: "0", secret: false },
      { key: DEEPSEEK_DOCUMENTS, value: String(deepseekDocuments), defaultValue: "false", secret: false },
      { key: DOCUMENTS, value: enabled ? "1" : "0", defaultValue: "0", secret: false },
      { key: "DEEPSEEK_TELEGRAM_ASR", value: "true", defaultValue: "false", secret: false, overridden: true },
      { key: "DEEPSEEK_QQ_PRIVATE", value: "true", secret: false },
      { key: SECRETS, value: "do-not-render-secret", secret: true },
    ],
  }, meta: {},
});

afterEach(() => vi.unstubAllGlobals());

describe("Telegram capability settings", () => {
  it("does not turn on private documents by enabling DeepSeek excerpts", async () => {
    let deepseekDocuments = false;
    const fetch = vi.fn((_url: string, init?: RequestInit) => {
      if (init?.method !== "PATCH") return Promise.resolve(snapshot(false, false, deepseekDocuments));
      expect(JSON.parse(String(init.body))).toEqual({
        version: "v1", changes: [{ key: DEEPSEEK_DOCUMENTS, value: "true" }],
      });
      deepseekDocuments = true;
      return Promise.resolve(Response.json({ data: { updatedKeys: [DEEPSEEK_DOCUMENTS], restartRequired: true }, meta: {} }));
    });
    vi.stubGlobal("fetch", fetch);
    render(<TelegramCapabilities />);
    fireEvent.click(screen.getByRole("button", { name: "打开 Telegram 能力开关" }));
    const excerptSwitch = await screen.findByRole("switch", { name: "DeepSeek 私聊文档摘录" });
    expect(excerptSwitch).not.toBeChecked();
    expect(screen.getByText(/只传本地摘录/)).toBeInTheDocument();
    fireEvent.click(excerptSwitch);
    fireEvent.click(screen.getByRole("button", { name: "保存 Telegram 能力开关" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3));
    expect(screen.getByRole("switch", { name: "DeepSeek 私聊文档摘录" })).toBeChecked();
    expect(screen.getByRole("switch", { name: /^私聊文档$/ })).not.toBeChecked();
  });

  it("saves sandbox execution independently without enabling file tools", async () => {
    let execution = false;
    const fetch = vi.fn((url: string, init?: RequestInit) => {
      expect(url).toBe("/webui/api/v1/environment");
      if (init?.method !== "PATCH") return Promise.resolve(snapshot(false, execution));
      expect(JSON.parse(String(init.body))).toEqual({
        version: "v1", changes: [{ key: EXECUTION, value: "1" }],
      });
      execution = true;
      return Promise.resolve(Response.json({ data: { updatedKeys: [EXECUTION], restartRequired: true }, meta: {} }));
    });
    vi.stubGlobal("fetch", fetch);
    render(<TelegramCapabilities />);
    fireEvent.click(screen.getByRole("button", { name: "打开 Telegram 能力开关" }));
    const executionSwitch = await screen.findByRole("switch", { name: "私聊沙箱离线执行" });
    expect(executionSwitch).not.toBeChecked();
    expect(screen.getByText(/另需启用沙箱文件工具/)).toBeInTheDocument();
    fireEvent.click(executionSwitch);
    fireEvent.click(screen.getByRole("button", { name: "保存 Telegram 能力开关" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3));
    expect(screen.getByRole("switch", { name: "私聊沙箱离线执行" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "私聊沙箱文件工具" })).not.toBeChecked();
  });

  it("saves only the changed Telegram flag with the current version and no restart", async () => {
    let enabled = false;
    const fetch = vi.fn((url: string, init?: RequestInit) => {
      expect(url).toBe("/webui/api/v1/environment");
      if (init?.method !== "PATCH") return Promise.resolve(snapshot(enabled));
      expect(JSON.parse(String(init.body))).toEqual({
        version: "v1",
        changes: [{ key: DOCUMENTS, value: "1" }],
      });
      enabled = true;
      return Promise.resolve(Response.json({ data: { updatedKeys: [DOCUMENTS], restartRequired: true }, meta: {} }));
    });
    vi.stubGlobal("fetch", fetch);
    render(<TelegramCapabilities />);
    expect(fetch).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "打开 Telegram 能力开关" }));
    const documents = await screen.findByRole("switch", { name: "私聊文档" });
    expect(documents).not.toBeChecked();
    expect(screen.getByRole("switch", { name: "私聊语音转写" })).toBeDisabled();
    expect(screen.queryByText(/do-not-render-secret|DEEPSEEK_QQ_PRIVATE/)).not.toBeInTheDocument();
    fireEvent.click(documents);
    fireEvent.click(screen.getByRole("button", { name: "保存 Telegram 能力开关" }));
    await screen.findByText(/本页不会触发重启/);
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3));
    expect(screen.getByRole("switch", { name: "私聊文档" })).toBeChecked();
  });
});
