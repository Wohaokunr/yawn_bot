// 代码沙箱页的接口封装。上传走原始请求体（后端不依赖 multipart）。
import { api, ApiError } from "../api";
import type {
  ComputerKit,
  SandboxFileListing,
  SandboxInboxPage,
  SandboxPackages,
  SandboxRunDetail,
  SandboxRunResult,
  SandboxRunsPage,
  SandboxSettings,
  SandboxStats,
  SandboxStatus,
  SandboxUsage,
  SandboxWorkspace,
} from "./types";

const BASE = "/sandbox";

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "" || value === false) continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

const ws = (workspace: string) => encodeURIComponent(workspace);

export const sandboxApi = {
  status: (refresh = false, signal?: AbortSignal) =>
    api<SandboxStatus>(`${BASE}/status${query({ refresh })}`, { signal }).then((r) => r.data),
  kits: (signal?: AbortSignal) => api<ComputerKit[]>(BASE + "/kits", { signal }).then((r) => r.data),
  stats: (signal?: AbortSignal) => api<SandboxStats>(`${BASE}/stats`, { signal }).then((r) => r.data),
  packages: (signal?: AbortSignal) => api<SandboxPackages>(`${BASE}/packages`, { signal }).then((r) => r.data),
  runs: (
    filters: { workspace?: string; status?: string; q?: string; before?: number | null; limit?: number },
    signal?: AbortSignal,
  ) => api<SandboxRunsPage>(`${BASE}/runs${query(filters)}`, { signal }).then((r) => r.data),
  run: (runId: string, signal?: AbortSignal) =>
    api<SandboxRunDetail>(`${BASE}/runs/${encodeURIComponent(runId)}`, { signal }).then((r) => r.data),
  cancel: (runId: string) =>
    api<{ cancelled: boolean }>(`${BASE}/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" }).then((r) => r.data),
  workspaces: (signal?: AbortSignal) =>
    api<{ items: SandboxWorkspace[] }>(`${BASE}/workspaces`, { signal }).then((r) => r.data.items),
  files: (workspace: string, prefix = "", signal?: AbortSignal) =>
    api<SandboxFileListing>(`${BASE}/workspaces/${ws(workspace)}/files${query({ prefix, dirs: 1 })}`, { signal }).then((r) => r.data),
  inbox: (filters: { group?: string; status?: string; type?: string; limit?: number }, signal?: AbortSignal) =>
    api<SandboxInboxPage>(`${BASE}/inbox${query(filters)}`, { signal }).then((r) => r.data),
  deleteMany: (workspace: string, paths: string[]) =>
    api<{ removed: number; deleted: string[]; failed: Array<{ path: string; error: string }> }>(
      `${BASE}/workspaces/${ws(workspace)}/delete`,
      { method: "POST", body: JSON.stringify({ paths }) },
    ).then((r) => r.data),
  rename: (workspace: string, from: string, to: string, overwrite = false) =>
    api<{ file: { path: string; size: number } }>(`${BASE}/workspaces/${ws(workspace)}/rename`, {
      method: "POST",
      body: JSON.stringify({ from, to, overwrite }),
    }).then((r) => r.data),
  mkdir: (workspace: string, path: string) =>
    api<{ path: string }>(`${BASE}/workspaces/${ws(workspace)}/mkdir`, { method: "POST", body: JSON.stringify({ path }) }).then((r) => r.data),
  preview: (workspace: string, path: string, signal?: AbortSignal) =>
    api<{ text: string; truncated: boolean; kind: string }>(
      `${BASE}/workspaces/${ws(workspace)}/file${query({ path, preview: 1 })}`,
      { signal },
    ).then((r) => r.data),
  deleteFile: (workspace: string, path: string) =>
    api<{ removed: number }>(`${BASE}/workspaces/${ws(workspace)}/file${query({ path })}`, { method: "DELETE" }).then((r) => r.data),
  resetWorkspace: (workspace: string, forgetHistory: boolean) =>
    api<{ removed: number; cancelled: number; historyRemoved: number }>(
      `${BASE}/workspaces/${ws(workspace)}${query({ forgetHistory })}`,
      { method: "DELETE" },
    ).then((r) => r.data),
  consoleRun: (body: { code: string; workspace: string; timeoutSeconds?: number | null }) =>
    api<SandboxRunResult>(`${BASE}/console/run`, { method: "POST", body: JSON.stringify(body) }).then((r) => r.data),
  settings: (signal?: AbortSignal) =>
    api<{ settings: SandboxSettings; defaults: SandboxSettings }>(`${BASE}/settings`, { signal }).then((r) => r.data),
  saveSettings: (settings: SandboxSettings) =>
    api<{ settings: SandboxSettings }>(`${BASE}/settings`, { method: "PUT", body: JSON.stringify(settings) }).then((r) => r.data.settings),
  usage: (signal?: AbortSignal) => api<SandboxUsage>(`${BASE}/usage`, { signal }).then((r) => r.data),
  prune: () =>
    api<{ at: number; removed: number; retentionDays: number }>(`${BASE}/maintenance/prune`, { method: "POST" }).then((r) => r.data),
};

/** 文件直链：图片/音频可内联，其余由后端强制作为附件下载。 */
export function sandboxFileUrl(workspace: string, path: string, download = false): string {
  return `/webui/api/v1${BASE}/workspaces/${ws(workspace)}/file${query({ path, download })}`;
}

/** 上传冲突（同名文件已存在且没要求覆盖）。 */
export class UploadConflictError extends ApiError {}

/**
 * 上传一个本地文件到工作区（原始请求体）。``overwrite=false`` 时同名文件会得到
 * {@link UploadConflictError}，由页面让管理员选“覆盖 / 保留两个 / 跳过”。
 * 传了 ``onProgress`` 就用 XHR 以便显示进度。
 */
export async function uploadSandboxFile(
  workspace: string,
  path: string,
  file: Blob,
  options: { overwrite?: boolean; onProgress?: (percent: number) => void } = {},
): Promise<void> {
  const params = query({ path, overwrite: options.overwrite === false ? "false" : "true" });
  try {
    await api(BASE + "/workspaces/" + ws(workspace) + "/upload" + params, {
      method: "POST", body: file, onProgress: options.onProgress,
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 409 && error.message !== "登录会话已切换") {
      throw new UploadConflictError(error.status, error.message);
    }
    throw error;
  }
}
