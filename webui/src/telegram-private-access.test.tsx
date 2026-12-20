import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { api } from "./api";
import TelegramPrivateAccess from "./telegram-private-access";

vi.mock("./api", () => ({ api: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("shows Telegram pending stickers and approves only the selected entry", async () => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })));
  vi.stubGlobal("ResizeObserver", class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  });
  const apiMock = vi.mocked(api);
  apiMock.mockResolvedValueOnce({
    data: { enabled: true, stickerIntake: true, hasMore: false, items: [{ botId: "12", userId: "100", active: true, enrolled: true }] },
    meta: {},
  }).mockResolvedValueOnce({
    data: { platform: "telegram", items: [{ ref: "review-ref", name: "眨眼", tags: ["开心"] }] },
    meta: {},
  }).mockResolvedValueOnce({ data: { approved: true }, meta: {} });

  render(<MemoryRouter><TelegramPrivateAccess /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: "查看 /start 用户" }));
  fireEvent.click(await screen.findByRole("button", { name: "审核表情" }));
  const image = await screen.findByRole("img", { name: "眨眼" });
  expect(image.getAttribute("src")).toBe("/webui/api/v1/telegram-private-access/12/100/stickers/review-ref");
  fireEvent.click(screen.getByRole("button", { name: "批准表情" }));
  fireEvent.click(await screen.findByRole("button", { name: /^批\s*准$/ }));
  await waitFor(() => expect(apiMock).toHaveBeenLastCalledWith(
    "/telegram-private-access/12/100/stickers/review-ref/approve", { method: "POST" },
  ));
  expect(await screen.findByText("没有待审核的表情。")).toBeTruthy();
});
