# ruff: noqa: E501,PLR0913
"""代码沙箱 runner 的异步客户端（Bot 与 WebUI 共用）。

runner 跑在独立容器里（只接一张挡住内网的出网网络，或完全无网络），默认经 Unix socket 通信
（``AGENT_SANDBOX_URL=unix:///run/yawnbot-sandbox/runner.sock``）；开发时也可以
指向带 token 的 ``http://127.0.0.1:8790``。地址为空表示不启用沙箱。

这里只做传输与错误归一：沙箱离线、超时、返回错误都变成 ``SandboxError``，
调用方据 ``code`` 决定怎么告诉模型或管理员，绝不让异常冒到监听器里。
"""

from __future__ import annotations

import os
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlparse

import httpx

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

DEFAULT_SANDBOX_URL = "unix:///run/yawnbot-sandbox/runner.sock"
_HEALTH_TTL_SECONDS = 15.0
# 执行请求的 HTTP 超时 = 代码时限 + 排队等待 + 余量。
_RUN_TIMEOUT_GRACE = 45.0
_DEFAULT_TIMEOUT = 10.0
RUN_NOT_STARTED = frozenset({"busy", "rejected"})
RUN_HISTORY_STATUSES = frozenset({
    "rejected",
    "ok", "error", "timeout", "cpu_limit", "memory_limit", "disk_limit",
    "output_limit", "cancelled", "killed",
})
_RUN_TERMINAL = RUN_HISTORY_STATUSES | RUN_NOT_STARTED
_PRE_RUN_REJECTION = frozenset({
    "invalid_code", "invalid_language", "invalid_workspace", "not_isolated", "unauthorized",
})


class SandboxError(Exception):
    """沙箱不可用或拒绝请求。``code`` 是 runner 的错误码或本地分类。"""

    def __init__(self, code: str, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status

    @classmethod
    def uncertain_run(cls) -> SandboxError:
        return cls("uncertain_run", "没有收到可核实的执行结果。未自动重试，请先查看运行记录。")


@dataclass(frozen=True, slots=True)
class SandboxEndpoint:
    url: str
    token: str

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    @property
    def transport_label(self) -> str:
        if not self.url:
            return "disabled"
        return "unix" if self.url.startswith("unix://") else "tcp"


def is_text_file(path: str, kind: str) -> bool:
    """执行端的 table 类型同时包含纯文本表和二进制工作簿。"""
    if kind == "table":
        return path.lower().endswith((".csv", ".tsv"))
    return kind in {"text", "vector"}


def sandbox_endpoint() -> SandboxEndpoint:
    raw = os.environ.get("AGENT_SANDBOX_URL")
    url = DEFAULT_SANDBOX_URL if raw is None else raw.strip()
    return SandboxEndpoint(url=url, token=os.environ.get("AGENT_SANDBOX_TOKEN", "").strip())


def _client(endpoint: SandboxEndpoint, timeout: float) -> httpx.AsyncClient:
    headers = {"User-Agent": "yawnbot-sandbox-client"}
    if endpoint.token:
        headers["Authorization"] = f"Bearer {endpoint.token}"
    if endpoint.url.startswith("unix://"):
        if not hasattr(socket, "AF_UNIX"):
            raise SandboxError("misconfigured", "当前系统不支持 Unix socket，请配置 HTTP 沙箱地址")
        socket_path = endpoint.url[len("unix://") :]
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        return httpx.AsyncClient(
            transport=transport,
            base_url="http://sandbox",
            headers=headers,
            timeout=timeout,
        )
    parsed = urlparse(endpoint.url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SandboxError("misconfigured", "AGENT_SANDBOX_URL 必须是 unix:// 或 http(s):// 地址")
    return httpx.AsyncClient(
        base_url=endpoint.url.rstrip("/"),
        headers=headers,
        timeout=timeout,
        # 沙箱地址由运维配置，不走系统代理，也不跟随重定向。
        trust_env=False,
        follow_redirects=False,
    )


_UPLOAD_CHUNK = 1024 * 1024


def upload_timeout(size: int) -> float:
    """上传的 HTTP 超时：60 秒起，每 MB 再加 1 秒（本机 socket，1GB 也就十几秒）。"""

    return 60.0 + size / (1024 * 1024)


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    import asyncio

    with path.open("rb") as handle:
        while True:
            chunk = await asyncio.to_thread(handle.read, _UPLOAD_CHUNK)
            if not chunk:
                break
            yield chunk


class SandboxClient:
    def __init__(self, endpoint: SandboxEndpoint | None = None) -> None:
        self.endpoint = endpoint or sandbox_endpoint()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        content: Any = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
        raw: bool = False,
    ) -> Any:
        if not self.endpoint.enabled:
            raise SandboxError("disabled", "代码沙箱未配置（AGENT_SANDBOX_URL 为空）")
        try:
            async with _client(self.endpoint, timeout) as client:
                response = await client.request(
                    method,
                    f"/v1{path}",
                    json=json_body,
                    content=content,
                    headers=headers,
                    params={key: value for key, value in (params or {}).items() if value is not None},
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise SandboxError("offline", "代码沙箱未运行或无法连接") from exc
        except httpx.TimeoutException as exc:
            raise SandboxError("timeout", "代码沙箱响应超时") from exc
        except (httpx.HTTPError, OSError) as exc:
            raise SandboxError("transport", "代码沙箱传输中断") from exc
        if response.status_code >= 400:  # noqa: PLR2004
            code = "http_error"
            message = f"代码沙箱返回错误（HTTP {response.status_code}）"
            try:
                error = response.json().get("error") or {}
                code = str(error.get("code") or code)
                message = str(error.get("message") or message)
            except ValueError:
                pass
            raise SandboxError(code, message, status=response.status_code)
        if raw:
            return response
        try:
            body = response.json()
        except ValueError as exc:
            raise SandboxError("bad_response", "代码沙箱返回了无法解析的数据") from exc
        return body.get("data") if isinstance(body, dict) else body

    # ── 状态 ────────────────────────────────────────────────────────────────

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/health", timeout=5.0)

    async def stats(self) -> dict[str, Any]:
        return await self._request("GET", "/stats", timeout=10.0)

    async def packages(self) -> dict[str, Any]:
        return await self._request("GET", "/packages")

    # ── 执行 ────────────────────────────────────────────────────────────────

    async def run(
        self,
        workspace: str,
        code: str,
        *,
        limits: dict[str, int] | None = None,
        meta: dict[str, Any] | None = None,
        language: str = "python",
        network: bool | None = None,
    ) -> dict[str, Any]:
        timeout = float((limits or {}).get("timeout_seconds") or 30) + _RUN_TIMEOUT_GRACE
        body: dict[str, Any] = {"workspace": workspace, "code": code, "limits": limits or {}, "meta": meta or {}}
        if language != "python":
            # 旧 runner 不认识 language 字段；Python 运行不带它，保持向后兼容。
            body["language"] = language
        if network is not None:
            # 1.2 起 runner 按工作区放行/拦截外网；旧 runner 忽略这个字段。
            body["network"] = network
        try:
            result = await self._request("POST", "/run", json_body=body, timeout=timeout)
        except SandboxError as exc:
            # 只有未连上或执行端明确拒绝时，才能确定代码没有运行。
            if exc.status is None and exc.code in {"offline", "disabled", "misconfigured"}:
                raise
            if exc.status is not None and exc.code in _PRE_RUN_REJECTION:
                raise
            raise SandboxError.uncertain_run() from exc
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("status"), str)
            or result["status"] not in _RUN_TERMINAL
            or result.get("workspace", workspace) != workspace
        ):
            raise SandboxError.uncertain_run()
        return result

    async def runs(self, **filters: Any) -> dict[str, Any]:
        return await self._request("GET", "/runs", params=filters)

    async def run_detail(self, run_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/runs/{quote(run_id, safe='')}")

    async def cancel(self, run_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/runs/{quote(run_id, safe='')}/cancel")

    # ── 工作区 ──────────────────────────────────────────────────────────────

    async def workspaces(self) -> dict[str, Any]:
        return await self._request("GET", "/workspaces", timeout=20.0)

    async def list_files(
        self, workspace: str, *, prefix: str = "", limit: int = 200, dirs: bool = False,
        direct: bool = False, name_contains: str = "",
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/workspaces/{quote(workspace, safe='')}/files",
            params={
                "prefix": prefix or None, "limit": limit, "dirs": "1" if dirs else None,
                **({"direct": "1"} if direct else {}),
                **({"name_contains": name_contains} if name_contains else {}),
            },
        )

    async def read_file(self, workspace: str, path: str, *, max_bytes: int | None = None) -> tuple[bytes, str, str]:
        response = await self._request(
            "GET",
            f"/workspaces/{quote(workspace, safe='')}/file",
            params={"path": path, "max_bytes": max_bytes},
            timeout=30.0,
            raw=True,
        )
        return (
            response.content,
            response.headers.get("Content-Type", "application/octet-stream"),
            response.headers.get("X-File-Kind", "other"),
        )

    async def write_file(
        self,
        workspace: str,
        path: str,
        data: bytes | Path,
        *,
        overwrite: bool = True,
        quota_mb: int | None = None,
    ) -> dict[str, Any]:
        """写文件进工作区。``data`` 给 ``Path`` 时边读边传（大附件不整块进内存）。

        旧 runner 不认识 overwrite/quota_mb 参数；只在需要时才带上。
        """

        params = {"path": path, "overwrite": None if overwrite else "0", "quota_mb": quota_mb}
        if isinstance(data, Path):
            size = data.stat().st_size  # noqa: ASYNC240 - 只取一次元数据
            return await self._request(
                "PUT",
                f"/workspaces/{quote(workspace, safe='')}/file",
                params=params,
                content=_file_chunks(data),
                headers={"Content-Length": str(size)},
                timeout=upload_timeout(size),
            )
        return await self._request(
            "PUT",
            f"/workspaces/{quote(workspace, safe='')}/file",
            params=params,
            content=data,
            timeout=upload_timeout(len(data)),
        )

    async def network(self) -> dict[str, Any]:
        return await self._request("GET", "/network")

    async def transfer_regular_file(
        self, workspace: str, *, operation: str, source: str, target: str,
        sha256: str, quota_mb: int,
    ) -> dict[str, Any]:
        """This route never falls back to an older overwrite-capable API."""
        return await self._request(
            "POST", f"/workspaces/{quote(workspace, safe='')}/regular-file-transfer",
            json_body={
                "operation": operation, "source": source, "target": target,
                "sha256": sha256, "quota_mb": quota_mb,
            },
        )

    async def rename_file(
        self, workspace: str, source: str, target: str, *, overwrite: bool = False
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/workspaces/{quote(workspace, safe='')}/rename",
            json_body={"from": source, "to": target, "overwrite": overwrite},
        )

    async def make_dir(self, workspace: str, path: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/workspaces/{quote(workspace, safe='')}/mkdir",
            json_body={"path": path},
        )

    async def delete_file(
        self, workspace: str, path: str, *, file_only: bool = False,
    ) -> dict[str, Any]:
        resource = "regular-file" if file_only else "file"
        return await self._request(
            "DELETE",
            f"/workspaces/{quote(workspace, safe='')}/{resource}",
            params={"path": path},
        )

    async def reset_workspace(self, workspace: str, *, forget_history: bool = False) -> dict[str, Any]:
        return await self._request(
            "DELETE",
            f"/workspaces/{quote(workspace, safe='')}",
            params={"forget_history": "1" if forget_history else None},
            timeout=60.0,
        )

    async def prune(self) -> dict[str, Any]:
        return await self._request("POST", "/maintenance/prune", timeout=120.0)


class _HealthCache:
    """进程内的短期健康缓存：工具发现每轮都要知道沙箱在不在，不能每次都打 socket。"""

    def __init__(self) -> None:
        self.value: dict[str, Any] | None = None
        self.error: SandboxError | None = None
        self.checked_at = 0.0

    def fresh(self) -> bool:
        return time.monotonic() - self.checked_at < _HEALTH_TTL_SECONDS

    def remember(self, value: dict[str, Any] | None, error: SandboxError | None) -> None:
        self.value = value
        self.error = error
        self.checked_at = time.monotonic()


_health_cache = _HealthCache()


async def cached_health(*, refresh: bool = False) -> tuple[dict[str, Any] | None, SandboxError | None]:
    """返回 (health, error)；任何失败都只体现在 error 里，不抛异常。"""

    if not refresh and _health_cache.checked_at and _health_cache.fresh():
        return _health_cache.value, _health_cache.error
    try:
        value = await SandboxClient().health()
    except SandboxError as exc:
        _health_cache.remember(None, exc)
        return None, exc
    _health_cache.remember(value, None)
    return value, None


def peek_health() -> tuple[dict[str, Any] | None, SandboxError | None, bool]:
    """同步读取上次健康检查结果（不发请求）；第三项表示是否还新鲜。"""

    return _health_cache.value, _health_cache.error, bool(_health_cache.checked_at and _health_cache.fresh())


def supports_language(health: dict[str, Any] | None, language: str) -> bool:
    """runner 是否支持某种运行语言；旧 runner 的 health 没有 languages，只当作支持 Python。"""

    if language == "python":
        return True
    languages = (health or {}).get("languages")
    return isinstance(languages, list) and language in languages


def supports_feature(health: dict[str, Any] | None, feature: str) -> bool:
    """runner 是否声明了某个可选能力（重命名、上传防覆盖……）；旧 runner 一律没有。"""

    features = (health or {}).get("features")
    return isinstance(features, list) and feature in features


def reset_health_cache() -> None:
    _health_cache.remember(None, None)
    _health_cache.checked_at = 0.0


def workspace_for_group(group_id: int) -> str:
    return f"g{int(group_id)}"


ADMIN_WORKSPACE = "admin"


__all__ = [
    "ADMIN_WORKSPACE",
    "DEFAULT_SANDBOX_URL",
    "SandboxClient",
    "SandboxEndpoint",
    "SandboxError",
    "cached_health",
    "peek_health",
    "reset_health_cache",
    "sandbox_endpoint",
    "supports_feature",
    "supports_language",
    "workspace_for_group",
]
