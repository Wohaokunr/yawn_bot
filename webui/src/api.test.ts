import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, apiBlob, setCsrfToken } from "./api";

describe("api client", () => {
  afterEach(() => { vi.unstubAllGlobals(); setCsrfToken("", null); });

  it("adds the CSRF header to mutations", async () => {
    setCsrfToken("csrf-value");
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ data: {}, meta: {} }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await api("/groups/1/features/rpg", { method: "PATCH", body: "{}" });
    const request = fetchMock.mock.calls[0][1] as RequestInit;
    expect((request.headers as Headers).get("X-CSRF-Token")).toBe("csrf-value");
  });

  it("refreshes a stale CSRF token from the session once and retries the write", async () => {
    setCsrfToken("stale", "admin");
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(json({ error: { message: "CSRF 校验失败", fields: {} } }, 403))
      .mockResolvedValueOnce(json({ data: { role: "admin", csrfToken: "fresh" }, meta: {} }))
      .mockResolvedValueOnce(json({ data: { ok: true }, meta: {} }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api("/groups/1/features/rpg", { method: "PATCH", body: "{}" })).resolves.toMatchObject({ data: { ok: true } });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[1][0]).toBe("/webui/api/v1/auth/session");
    expect(((fetchMock.mock.calls[2][1] as RequestInit).headers as Headers).get("X-CSRF-Token")).toBe("fresh");
  });

  it("never replays a previous account's request after another QQ login", async () => {
    setCsrfToken("old", "user", "alice");
    const switched = vi.fn();
    window.addEventListener("yawnbot-session-changed", switched, { once: true });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ error: { message: "CSRF 校验失败" } }, { status: 403 }))
      .mockResolvedValueOnce(Response.json({ data: { role: "user", sessionKey: "bob", csrfToken: "new" } }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api("/me/password", { method: "POST" })).rejects.toMatchObject({ status: 403 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(switched).toHaveBeenCalledOnce();
  });

  it("binds reads to the page's session and never returns an old in-flight response", async () => {
    setCsrfToken("token", "user", "first");
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ data: { secret: "old" } }));
    vi.stubGlobal("fetch", fetchMock);
    const pending = api("/me/inbox");
    expect(fetchMock.mock.calls[0][1].headers.get("X-Yawn-Session")).toBe("first");
    setCsrfToken("new", "user", "second");
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });

  it("binds both uploads and binary responses to the initiating session", async () => {
    setCsrfToken("csrf", "admin", "station-a");
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ data: { ok: true } }))
      .mockResolvedValueOnce(new Response("audio"));
    vi.stubGlobal("fetch", fetchMock);
    await api("/sandbox/workspaces/admin/upload", { method: "POST", body: new Blob(["hello"]) });
    expect(fetchMock.mock.calls[0][1].headers.get("Content-Type")).toBe("application/octet-stream");
    const pending = apiBlob("/voice", { method: "POST", body: "{}" });
    expect(fetchMock.mock.calls[1][1].headers.get("X-Yawn-Session")).toBe("station-a");
    setCsrfToken("next", "admin", "station-b");
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });

  it("does not retry a non-CSRF 403", async () => {
    setCsrfToken("token", "admin");
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { message: "需要管理员权限", fields: {} } }), { status: 403, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api("/groups/1/features/rpg", { method: "PATCH", body: "{}" })).rejects.toMatchObject({ status: 403 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("preserves conflict status and message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { message: "配置已更新", fields: {} } }), { status: 409, headers: { "Content-Type": "application/json" } })));
    await expect(api("/agent/groups/1/config")).rejects.toMatchObject({ status: 409, message: "配置已更新" } satisfies Partial<ApiError>);
  });
});
