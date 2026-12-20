import type { AuthSessionData } from "./auth-session";

export interface ApiEnvelope<T> {
  data: T;
  meta: Record<string, unknown> & {
    page?: number;
    pageSize?: number;
    platform?: string;
    total?: number;
  };
}

interface ApiFailure {
  error?: { code?: string; message?: string; fields?: Record<string, string> };
}

export class ApiError extends Error {
  status: number;
  fields: Record<string, string>;

  constructor(status: number, message: string, fields: Record<string, string> = {}) {
    super(message);
    this.status = status;
    this.fields = fields;
  }
}

let csrfToken = "";
let sessionRole: string | null = null;
let sessionKey: string | undefined;

const CSRF_FAILURE_MESSAGE = "CSRF 校验失败";
const MUTATING_METHODS = ["POST", "PUT", "PATCH", "DELETE"];

export function setCsrfToken(value: string, role?: string | null, key?: string): void {
  csrfToken = value;
  if (role !== undefined) {
    sessionRole = role;
    sessionKey = key;
  }
}

type ApiOptions = RequestInit & { onProgress?: (percent: number) => void };

function request(path: string, init: ApiOptions): Promise<Response> {
  const { onProgress, ...options } = init;
  const headers = new Headers(init.headers);
  const method = (init.method ?? "GET").toUpperCase();
  if (sessionKey && path !== "/auth/session") headers.set("X-Yawn-Session", sessionKey);
  if (MUTATING_METHODS.includes(method) && csrfToken) headers.set("X-CSRF-Token", csrfToken);
  const body = init.body;
  if (body && !headers.has("Content-Type")) {
    headers.set("Content-Type", body instanceof Blob ? "application/octet-stream" : "application/json");
  }
  const url = "/webui/api/v1" + path;
  if (!onProgress || !(body instanceof Blob)) {
    return fetch(url, { ...options, headers, credentials: "same-origin" });
  }
  // fetch 没有上传进度事件。仅传输层有差异，鉴权、冲突和续签逻辑共用。
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(method, url);
    headers.forEach((value, key) => xhr.setRequestHeader(key, value));
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(Math.round(event.loaded / event.total * 100));
    };
    xhr.onload = () => resolve(new Response(xhr.responseText, { status: xhr.status }));
    xhr.onerror = () => reject(new ApiError(0, "网络错误，上传中断"));
    xhr.send(body);
  });
}

/** 续签保留会话标识。切换了账号或重新登录时，旧页面里的写操作不能重放。 */
export function acceptSession(data: AuthSessionData): boolean {
  if (sessionRole !== null && (sessionRole !== data.role || sessionKey !== data.sessionKey)) {
    window.dispatchEvent(new CustomEvent("yawnbot-session-changed", { detail: data }));
    return false;
  }
  setCsrfToken(data.csrfToken, data.role, data.sessionKey);
  return true;
}

async function refreshSession(expectedKey: string | undefined): Promise<boolean> {
  const response = await request("/auth/session", {});
  if (!response.ok) {
    if (response.status === 401 && sessionKey === expectedKey) window.dispatchEvent(new Event("yawnbot-auth-lost"));
    return false;
  }
  const payload: ApiEnvelope<AuthSessionData> = await response.json();
  return sessionKey === expectedKey && acceptSession(payload.data);
}

async function readApi<T>(path: string, init: ApiOptions, read: (response: Response) => Promise<T>): Promise<T> {
  const originKey = sessionKey;
  const assertCurrent = () => {
    if (originKey !== sessionKey) throw new DOMException("登录会话已切换", "AbortError");
  };
  for (let attempt = 0; ; attempt++) {
    const response = await request(path, init);
    assertCurrent();
    if (response.ok) {
      const result = await read(response);
      assertCurrent();
      return result;
    }
    const { error }: ApiFailure = await response.json().catch(() => ({}));
    assertCurrent();
    if (response.status === 401 && sessionRole !== null) window.dispatchEvent(new Event("yawnbot-auth-lost"));
    const staleToken = response.status === 403 && error?.message === CSRF_FAILURE_MESSAGE
      && MUTATING_METHODS.includes((init.method ?? "GET").toUpperCase());
    const switched = response.status === 409 && error?.message === "登录会话已切换";
    if (!attempt && (staleToken || switched)) {
      const renewed = await refreshSession(originKey).catch(() => false);
      if (staleToken && renewed && sessionKey === originKey) continue;
    }
    throw new ApiError(response.status, error?.message ?? "请求失败 (" + response.status + ")", error?.fields);
  }
}

export function api<T>(path: string, init: ApiOptions = {}): Promise<ApiEnvelope<T>> {
  return readApi(path, init, (response) => response.json());
}

export function apiBlob(path: string, init: RequestInit) {
  return readApi(path, init, async (response) => ({ blob: await response.blob(), headers: response.headers }));
}

export function openStatusStream(
  onMessage: (payload: { type: string; data?: unknown }) => void,
  onState: (state: "connecting" | "open" | "closed") => void,
): () => void {
  const owner = sessionKey;
  let stopped = false;
  let socket: WebSocket | null = null;
  let timer = 0;
  let attempt = 0;

  const connect = () => {
    if (stopped) return;
    onState("connecting");
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    socket = new WebSocket(`${protocol}//${window.location.host}/webui/api/v1/stream`);
    socket.onopen = () => {
      attempt = 0;
      onState("open");
    };
    socket.onmessage = (event) => {
      if (stopped || sessionKey !== owner) return;
      try {
        onMessage(JSON.parse(String(event.data)) as { type: string; data?: unknown });
      } catch {
        // Ignore malformed server frames and retain the authenticated connection.
      }
    };
    socket.onclose = (event) => {
      if (stopped || owner !== sessionKey) return;
      onState("closed");
      if (event.code === 4401) {
        window.dispatchEvent(new Event("yawnbot-auth-lost"));
        return;
      }
      // 4403：会话有效但无实时流权限，重连也不会成功。
      if (event.code === 4403 || event.code === 4002) return;
      if (!stopped) {
        const delay = Math.min(30_000, 1_000 * 2 ** attempt++);
        timer = window.setTimeout(connect, delay);
      }
    };
  };
  connect();
  return () => {
    stopped = true;
    window.clearTimeout(timer);
    socket?.close();
  };
}
