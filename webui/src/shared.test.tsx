import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { formatTime, useApiQuery, useDraftSafeServerData } from "./shared";

it("同一时段的曲线与详情使用北京时间，兼容 UTC 与无时区业务字段", () => {
  expect(formatTime("2026-12-18T08:27:19Z")).toBe("2026-12-18 16:27:19");
  expect(formatTime("2026-12-18T16:27:19+08:00")).toBe("2026-12-18 16:27:19");
  expect(formatTime("2026-12-18T16:27:19")).toBe("2026-12-18 16:27:19");
  expect(formatTime(Date.parse("2026-12-18T16:30:00Z"))).toBe("2026-12-19 00:30:00");
});

describe("useApiQuery", () => {
  it("关闭面板后中止在途请求，忽略刷新与过时返回，重新打开时再取数", async () => {
    let reply!: (value: string) => void;
    const fetcher = vi.fn((_: AbortSignal) => new Promise<string>((resolve) => { reply = resolve; }));
    const { result, rerender } = renderHook(
      (enabled: boolean) => useApiQuery({ enabled, queryKey: ["relations"], fetcher }),
      { initialProps: false },
    );
    expect(result.current.loading).toBe(false);
    expect(fetcher).not.toHaveBeenCalled();
    rerender(true);
    expect(fetcher).toHaveBeenCalledTimes(1);
    rerender(false);
    expect(fetcher.mock.calls[0][0].aborted).toBe(true);
    await act(async () => { result.current.reload(); reply("old"); });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(result.current.data).toBeNull();
    rerender(true);
    await act(async () => { reply("new"); });
    expect(result.current.data).toBe("new");
  });

  it("轮询从上次请求完成再计时，慢请求不会被下一轮取消", async () => {
    vi.useFakeTimers();
    let finish!: (value: number) => void;
    const fetcher = vi.fn((_: AbortSignal) => new Promise<number>((resolve) => { finish = resolve; }));
    const { result, unmount } = renderHook(() => useApiQuery({ queryKey: ["queue"], fetcher, pollMs: 5000 }));
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(12000); });
      expect(fetcher).toHaveBeenCalledTimes(1);
      expect(fetcher.mock.calls[0][0].aborted).toBe(false);
      await act(async () => { finish(2); });
      expect(result.current.data).toBe(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
      expect(fetcher).toHaveBeenCalledTimes(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(12000); });
      expect(fetcher).toHaveBeenCalledTimes(2);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("resolves data and clears initial loading", async () => {
    const { result } = renderHook(() => useApiQuery({
      queryKey: ["one"],
      fetcher: () => Promise.resolve({ value: 1 }),
    }));
    expect(result.current.initialLoading).toBe(true);
    expect(result.current.data).toBeNull();
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data).toEqual({ value: 1 });
    expect(result.current.error).toBe("");
  });

  it("captures rejection as error message", async () => {
    const { result } = renderHook(() => useApiQuery({
      queryKey: ["error"],
      fetcher: () => Promise.reject(new Error("boom")),
    }));
    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(result.current.data).toBeNull();
  });

  it("aborts an obsolete request immediately when queryKey changes", async () => {
    let firstRequestAborted = false;
    const { result, rerender } = renderHook(({ keyValue }) => useApiQuery({
      queryKey: ["page", keyValue],
      fetcher: (signal) => {
        if (keyValue === 1) {
          return new Promise<number>((_resolve, reject) => {
            signal.addEventListener("abort", () => {
              firstRequestAborted = true;
              reject(new DOMException("aborted", "AbortError"));
            });
          });
        }
        return Promise.resolve(2);
      },
    }), { initialProps: { keyValue: 1 } });

    rerender({ keyValue: 2 });
    expect(firstRequestAborted).toBe(true);
    await waitFor(() => expect(result.current.data).toBe(2));
    expect(result.current.error).toBe("");
  });

  it("ignores a late stale completion even when the obsolete fetcher does not reject on abort", async () => {
    let resolveFirst: ((value: number) => void) | null = null;
    let firstRequestAborted = false;
    const { result, rerender } = renderHook(({ keyValue }) => useApiQuery({
      queryKey: ["page", keyValue],
      fetcher: (signal) => {
        if (keyValue === 1) {
          return new Promise<number>((resolve) => {
            resolveFirst = resolve;
            signal.addEventListener("abort", () => { firstRequestAborted = true; });
          });
        }
        return Promise.resolve(2);
      },
    }), { initialProps: { keyValue: 1 } });

    rerender({ keyValue: 2 });
    expect(firstRequestAborted).toBe(true);
    await waitFor(() => expect(result.current.data).toBe(2));

    act(() => resolveFirst?.(1));
    await new Promise((resolve) => window.setTimeout(resolve, 0));
    expect(result.current.data).toBe(2);
    expect(result.current.error).toBe("");
  });

  it("only invalidates the matching resource and group scope", async () => {
    let calls = 0;
    const { result } = renderHook(() => useApiQuery({
      queryKey: ["agent-config", "100"],
      fetcher: () => Promise.resolve(++calls),
      invalidation: { resources: ["agent_config"], scope: { groupId: "100" } },
    }));
    await waitFor(() => expect(result.current.data).toBe(1));

    act(() => {
      window.dispatchEvent(new CustomEvent("yawnbot-entity-changed", {
        detail: { resource: "agent_config", scope: { groupId: "200" }, entityId: "100" },
      }));
    });
    await new Promise((resolve) => window.setTimeout(resolve, 0));
    expect(result.current.data).toBe(1);

    act(() => {
      window.dispatchEvent(new CustomEvent("yawnbot-entity-changed", {
        detail: { resource: "agent_memory", scope: { groupId: "100" }, entityId: "1" },
      }));
    });
    await new Promise((resolve) => window.setTimeout(resolve, 0));
    expect(result.current.data).toBe(1);

    act(() => {
      window.dispatchEvent(new CustomEvent("yawnbot-entity-changed", {
        detail: { resource: "agent_config", scope: { groupId: "100" }, entityId: "100" },
      }));
    });
    await waitFor(() => expect(result.current.data).toBe(2));
  });
});

describe("useDraftSafeServerData", () => {
  it("keeps a dirty draft intact when a newer server version arrives", async () => {
    const hydrate = vi.fn();
    const rebase = vi.fn();
    const v1 = { version: "v1", value: "old" };
    const v2 = { version: "v2", value: "remote" };
    const { result, rerender } = renderHook(
      ({ data, dirty }) => useDraftSafeServerData(data, dirty, hydrate, rebase),
      { initialProps: { data: v1, dirty: false } },
    );

    await waitFor(() => expect(hydrate).toHaveBeenCalledTimes(1));
    expect(hydrate).toHaveBeenLastCalledWith(v1);

    rerender({ data: v2, dirty: true });
    await waitFor(() => expect(result.current.remoteUpdate).toEqual(v2));
    expect(hydrate).toHaveBeenCalledTimes(1);

    act(() => result.current.keepDraft());
    expect(result.current.remoteUpdate).toBeNull();
    expect(rebase).toHaveBeenLastCalledWith(v2);
    expect(hydrate).toHaveBeenCalledTimes(1);
    rerender({ data: { ...v2 }, dirty: true });
    expect(result.current.remoteUpdate).toBeNull();
    rerender({ data: { version: "v3", value: "newer" }, dirty: true });
    await waitFor(() => expect(result.current.remoteUpdate?.version).toBe("v3"));
  });

  it("only overwrites the form after the user explicitly reloads the remote version", async () => {
    const hydrate = vi.fn();
    const v1 = { version: "v1", value: "old" };
    const v2 = { version: "v2", value: "remote" };
    const { result, rerender } = renderHook(
      ({ data, dirty }) => useDraftSafeServerData(data, dirty, hydrate),
      { initialProps: { data: v1, dirty: false } },
    );
    await waitFor(() => expect(hydrate).toHaveBeenCalledTimes(1));

    rerender({ data: v2, dirty: true });
    await waitFor(() => expect(result.current.remoteUpdate).toEqual(v2));
    act(() => result.current.reloadRemote());

    expect(hydrate).toHaveBeenCalledTimes(2);
    expect(hydrate).toHaveBeenLastCalledWith(v2);
    expect(result.current.remoteUpdate).toBeNull();
  });
});
