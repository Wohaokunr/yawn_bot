import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Suspense } from "react";
import { MemoryRouter, Outlet, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  lazyLoads: [] as string[],
  api: vi.fn(),
}));

vi.mock("./api", () => ({
  api: state.api,
  setCsrfToken: vi.fn(),
  acceptSession: () => true,
}));

vi.mock("./app-shell", () => ({
  Shell: () => (
    <Suspense fallback={<div>route loading</div>}>
      <Outlet />
    </Suspense>
  ),
}));

vi.mock("./login", () => ({ Login: () => <div>login page</div> }));
vi.mock("./guest-home", () => {
  state.lazyLoads.push("guest-home");
  return {
    GuestGroupsPage: () => <div>guest groups page</div>,
    GuestGroupPage: () => <div>guest group page</div>,
  };
});
vi.mock("./overview", () => ({
  OverviewPage: () => <div>overview page</div>,
  AI_OUTCOME_META: {},
  aiOutcomeMeta: vi.fn(),
  fanqieSummary: vi.fn(),
  formatLatency: vi.fn(),
  formatRate: vi.fn(),
  formatUptime: vi.fn(),
}));

vi.mock("./access-pages", () => {
  state.lazyLoads.push("access-pages");
  return {
    GroupsPage: () => <div>groups page</div>,
    GroupDetailPage: () => <div>group detail page</div>,
    UsersPage: () => <div>users page</div>,
  };
});
vi.mock("./agent", () => {
  state.lazyLoads.push("agent");
  return {
    AgentGroupsPage: () => <div>agent groups page</div>,
    AgentDetailPage: () => <div>agent detail page</div>,
  };
});
vi.mock("./games", () => {
  state.lazyLoads.push("games");
  return { GamesPage: () => <div>games page</div> };
});
vi.mock("./modules", () => {
  state.lazyLoads.push("modules");
  return { ModulesPage: () => <div>modules page</div> };
});
vi.mock("./fanqie", () => {
  state.lazyLoads.push("fanqie");
  return { FanqiePage: () => <div>fanqie page</div> };
});
vi.mock("./environment", () => {
  state.lazyLoads.push("environment");
  return { EnvironmentPage: () => <div>environment page</div> };
});
vi.mock("./audits", () => {
  state.lazyLoads.push("audits");
  return { WebAuditsPage: () => <div>audits page</div> };
});

vi.mock("./me/MeHomePage", () => ({ MeHomePage: () => <div>user home page</div> }));

import App from "./App";
import { notifySessionChange, SESSION_CHANNEL } from "./auth-session";
import { navForRole } from "./nav-config";

function RouteJump(): React.JSX.Element {
  const navigate = useNavigate();
  return <button onClick={() => navigate("/groups")}>open groups</button>;
}

describe("route lazy loading", () => {
  beforeEach(() => {
    state.lazyLoads.length = 0;
    state.api.mockReset();
    state.api.mockResolvedValue({
      data: {
        authenticated: true,
        role: "admin",
        csrfToken: "csrf",
        expiresAt: 123,
        capabilities: {
          adminConsole: true,
          adminWrite: true,
          realtimeAdminStream: true,
          guestGroupRead: false,
        },
      },
    });
  });

  it("loads only the route module that becomes active", async () => {
    render(
      <MemoryRouter initialEntries={["/overview"]}>
        <RouteJump />
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByText("overview page")).toBeInTheDocument();
    expect(state.lazyLoads).toEqual([]);

    fireEvent.click(screen.getByRole("button", { name: "open groups" }));
    expect(await screen.findByText("groups page")).toBeInTheDocument();
    await waitFor(() => expect(state.lazyLoads).toEqual(["access-pages"]));
  });

  it("refreshes available pages when the first reverse connection changes platform scope", async () => {
    const admin = { authenticated: true, role: "admin", csrfToken: "token", sessionKey: "one" };
    state.api.mockResolvedValueOnce({ data: { ...admin, platforms: ["telegram"] } })
      .mockResolvedValue({ data: { ...admin, platforms: ["qq", "telegram"] } });
    render(<MemoryRouter initialEntries={["/overview"]}><App /></MemoryRouter>);
    expect(await screen.findByText("overview page")).toBeInTheDocument();
    const push = (activePlatforms: string[]) =>
      fireEvent(window, new CustomEvent("yawnbot-overview", { detail: { activePlatforms } }));
    push(["telegram"]);
    expect(state.api).toHaveBeenCalledTimes(1);
    push(["qq", "telegram"]);
    push(["qq", "telegram"]);
    await waitFor(() => expect(state.api).toHaveBeenCalledTimes(2));
    expect(screen.getByText("overview page")).toBeInTheDocument();
  });

  it("keeps guest sessions out of admin routes and lazy modules", async () => {
    state.api.mockResolvedValueOnce({
      data: {
        authenticated: true,
        role: "guest",
        csrfToken: "guest-csrf",
        expiresAt: 123,
        capabilities: {
          adminConsole: false,
          adminWrite: false,
          realtimeAdminStream: false,
          guestGroupRead: true,
        },
      },
    });

    render(
      <MemoryRouter initialEntries={["/environment"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByText("guest groups page")).toBeInTheDocument();
    expect(screen.queryByText("environment page")).not.toBeInTheDocument();
    await waitFor(() => expect(state.lazyLoads).toEqual(["guest-home"]));
  });

  it("only notifies peers on a local login and preserves the guest group link", async () => {
    state.api.mockResolvedValueOnce({ data: { role: "guest", sessionKey: "local" } });
    render(<MemoryRouter initialEntries={["/guest/-1?login=guest"]}><App /></MemoryRouter>);
    expect(await screen.findByText("guest group page")).toBeInTheDocument();
    const peer = new BroadcastChannel(SESSION_CHANNEL);
    const received = new Promise((resolve) => { peer.onmessage = (event) => resolve(event.data); });
    notifySessionChange();
    expect(await received).toBeNull();
    peer.close();
    expect(state.api).toHaveBeenCalledTimes(1);
    expect(screen.getByText("guest group page")).toBeInTheDocument();
  });

  it("discards the old workspace when another tab replaces the login", async () => {
    render(<MemoryRouter initialEntries={["/overview"]}><App /></MemoryRouter>);
    expect(await screen.findByText("overview page")).toBeInTheDocument();
    state.api.mockResolvedValueOnce({ data: {
      authenticated: true, role: "guest", csrfToken: "guest", sessionKey: "other",
      capabilities: { guestGroupRead: true },
    } });
    const peer = new BroadcastChannel(SESSION_CHANNEL);
    peer.postMessage(null);
    peer.close();
    expect(await screen.findByText("guest groups page")).toBeInTheDocument();
    expect(screen.queryByText("overview page")).toBeNull();
  });

  it("redirects a guest away from an admin Agent config URL without loading the Agent module", async () => {
    state.api.mockResolvedValueOnce({
      data: {
        authenticated: true,
        role: "guest",
        csrfToken: "guest-csrf",
        expiresAt: 123,
        capabilities: {
          adminConsole: false,
          adminWrite: false,
          realtimeAdminStream: false,
          guestGroupRead: true,
        },
      },
    });

    render(
      <MemoryRouter initialEntries={["/agent/123?tab=config"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByText("guest groups page")).toBeInTheDocument();
    expect(screen.queryByText("agent group page")).not.toBeInTheDocument();
    expect(state.lazyLoads).not.toContain("agent");
    expect(state.lazyLoads).not.toContain("environment");
  });
  it.each(["guest", "user"] as const)("does not expose or fetch platform status for %s deep links", async (role) => {
    state.api.mockResolvedValueOnce({ data: { authenticated: true, role, capabilities: {} } });
    render(<MemoryRouter initialEntries={["/platform-status"]}><App /></MemoryRouter>);

    expect(await screen.findByText(role === "guest" ? "guest groups page" : "user home page")).toBeInTheDocument();
    expect(navForRole(role).some(({ key }) => key === "/platform-status")).toBe(false);
    expect(state.api.mock.calls.map(([path]) => path)).not.toContain("/platform-status");
    expect(state.api.mock.calls.map(([path]) => path)).not.toContain("/telegram-settings");
    expect(screen.queryByRole("button", { name: "打开单 Bot 设置" })).not.toBeInTheDocument();
  });

  it("opens the platform entry and fetches its snapshot for an admin", async () => {
    state.api.mockResolvedValueOnce({ data: { authenticated: true, role: "admin", capabilities: {} } });
    state.api.mockResolvedValueOnce({ data: { platforms: [] } });
    render(<MemoryRouter initialEntries={["/platform-status"]}><App /></MemoryRouter>);

    expect(await screen.findByText("暂无平台状态")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "管理平台接入" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "打开单 Bot 设置" })).toBeNull();
    expect(navForRole("admin").find(({ key }) => key === "/platform-status")?.label).toBe("平台连接");
  });
});
