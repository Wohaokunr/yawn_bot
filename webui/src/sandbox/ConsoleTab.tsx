import { CaretRightOutlined, ClearOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Empty, Input, InputNumber, Select, Tag, Tooltip } from "antd";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useApiQuery } from "../shared";
import { OutputBlock, RunFiles } from "./RunsTab";
import { sandboxApi } from "./sandbox-api";
import {
  CONSOLE_SNIPPETS,
  formatBytes,
  formatDuration,
  isInboxPath,
  readSnippet,
  runStatusMeta,
  sandboxNetwork,
  updateSearchParams,
  workspaceLabel,
} from "./sandbox-meta";
import type { SandboxFileListing, SandboxRunResult, SandboxStatus, SandboxWorkspace } from "./types";

// 代码草稿仅在本页存活期间按工作区保存。
export function ConsoleTab({ status, drafts }: { status: SandboxStatus; drafts: Map<string, string> }): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [searchParams, setSearchParams] = useSearchParams();
  // 从文件页“在控制台打开”跳过来时，带着工作区和要读取的文件。
  const opened = useRef({
    workspace: searchParams.get("sandbox.consoleWs"),
    path: searchParams.get("sandbox.open"),
    kind: searchParams.get("sandbox.openKind") ?? "other",
  });
  const [workspace, setWorkspace] = useState(() => opened.current.workspace ?? "admin");
  const draft = (id: string) => drafts.get(id) ?? CONSOLE_SNIPPETS[0].code;
  const [code, setCode] = useState(() => opened.current.path
    ? readSnippet(opened.current.path, opened.current.kind) : draft(workspace));
  const editor = useRef<HTMLTextAreaElement | null>(null);
  const [timeout, setTimeoutSeconds] = useState<number | null>(null);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<SandboxRunResult | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    drafts.set(workspace, code);
  }, [code, drafts, workspace]);

  function switchWorkspace(next: string) {
    setWorkspace(next);
    setCode(draft(next));
    setResult(null);
    setError("");
  }

  useEffect(() => {
    if (!opened.current.path && !opened.current.workspace) return;
    setSearchParams(updateSearchParams(searchParams, { "sandbox.consoleWs": null, "sandbox.open": null, "sandbox.openKind": null }), { replace: true });
  }, []);

  const filesQuery = useApiQuery<SandboxFileListing | null>({
    queryKey: ["sandbox-console-files", workspace],
    keepPreviousData: false,
    fetcher: (signal) => sandboxApi.files(workspace, "", signal),
  });
  const pathOptions = (filesQuery.data?.items ?? [])
    .slice()
    .sort((a, b) => Number(isInboxPath(b.path)) - Number(isInboxPath(a.path)) || b.mtime - a.mtime)
    .slice(0, 200)
    .map((item) => ({ value: item.path, label: `${isInboxPath(item.path) ? "附件 · " : ""}${item.path}`, kind: item.kind }));

  const insertAtCursor = (text: string) => {
    const target = editor.current;
    if (!target) {
      setCode(`${code}${code.endsWith("\n") || !code ? "" : "\n"}${text}`);
      return;
    }
    const { selectionStart, selectionEnd } = target;
    setCode(`${code.slice(0, selectionStart)}${text}${code.slice(selectionEnd)}`);
    window.requestAnimationFrame(() => {
      target.focus();
      target.setSelectionRange(selectionStart + text.length, selectionStart + text.length);
    });
  };

  const workspacesQuery = useApiQuery<SandboxWorkspace[]>({
    queryKey: ["sandbox-workspaces"],
    fetcher: (signal) => sandboxApi.workspaces(signal),
  });
  const options = [
    { value: "admin", label: "管理员控制台（独立工作区）" },
    ...(workspacesQuery.data ?? [])
      .filter((item) => item.id !== "admin")
      .map((item) => ({ value: item.id, label: workspaceLabel(item.id, item.groupName) })),
  ];
  const maxTimeout = Math.min(status.settings.timeoutSeconds, status.health?.ceilings.timeoutSeconds ?? 90);
  const canRun = status.consoleAvailable && code.trim().length > 0;

  const run = async () => {
    if (!canRun || running) return;
    setRunning(true);
    setResult(null);
    setError("");
    try {
      setResult(await sandboxApi.consoleRun({ code, workspace, timeoutSeconds: timeout }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "执行失败");
    } finally {
      setRunning(false);
    }
  };

  const meta = result ? runStatusMeta(result.status) : null;
  return (
    <div className="sbx-console">
      <div className="sbx-console-editor">
        <div className="sbx-toolbar">
          <Select aria-label="控制台工作区" value={workspace} onChange={switchWorkspace} disabled={running} options={options} style={{ minWidth: 240 }} showSearch optionFilterProp="label" />
          <Tooltip title={`留空用策略里的默认时限（${status.settings.timeoutSeconds}s）`}>
            <InputNumber
              min={1}
              max={maxTimeout}
              value={timeout}
              onChange={(value) => setTimeoutSeconds(typeof value === "number" ? value : null)}
              placeholder={`${status.settings.timeoutSeconds}`}
              addonAfter="秒"
              style={{ width: 120 }}
            />
          </Tooltip>
          <span className="sbx-toolbar-spacer" />
          <Select
            placeholder="插入示例"
            value={null}
            onChange={(key: string) => {
              const snippet = CONSOLE_SNIPPETS.find((item) => item.key === key);
              if (snippet) setCode(snippet.code);
            }}
            options={CONSOLE_SNIPPETS.map((item) => ({ value: item.key, label: item.label }))}
            style={{ width: 130 }}
          />
          <Tooltip title="把工作区里的文件路径插到光标处；「附件」来自收件箱">
            <Select
              placeholder="插入文件路径"
              value={null}
              showSearch
              optionFilterProp="label"
              disabled={!pathOptions.length}
              onChange={(path: string) => insertAtCursor(JSON.stringify(path))}
              options={pathOptions}
              style={{ width: 150 }}
              popupMatchSelectWidth={320}
              notFoundContent="没有文件"
            />
          </Tooltip>
          <Button icon={<ClearOutlined />} onClick={() => setCode("")}>清空</Button>
          <Button type="primary" icon={<CaretRightOutlined />} loading={running} disabled={!canRun} onClick={() => void run()}>
            运行
          </Button>
        </div>
        {workspace !== "admin" && (
          <Alert
            type="warning"
            showIcon
            className="sbx-gap"
            title={"当前工作区 · " + workspaceLabel(workspace)}
            description="代码能读写这个工作区的文件。控制台执行不计入会话配额，草稿仅在本页按工作区保留。"
          />
        )}
        <Input.TextArea
          ref={(instance) => {
            editor.current = instance?.resizableTextArea?.textArea ?? null;
          }}
          className="sbx-code"
          value={code}
          onChange={(event) => setCode(event.target.value)}
          onKeyDown={(event) => {
            if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
              event.preventDefault();
              void run();
            }
            if (event.key === "Tab" && !event.shiftKey) {
              // Tab 插入四个空格而不是跳出编辑框。
              event.preventDefault();
              const target = event.currentTarget;
              const { selectionStart, selectionEnd } = target;
              const next = `${code.slice(0, selectionStart)}    ${code.slice(selectionEnd)}`;
              setCode(next);
              window.requestAnimationFrame(() => target.setSelectionRange(selectionStart + 4, selectionStart + 4));
            }
          }}
          spellCheck={false}
          autoSize={{ minRows: 14, maxRows: 32 }}
          aria-label="Python 代码"
        />
        <p className="sbx-muted sbx-hint">Ctrl/⌘ + Enter 运行 · {status.health && sandboxNetwork(status.health).consoleHint} · 群聊附件位于 inbox/ · plt.show() 自动保存 PNG</p>
      </div>
      <div className="sbx-console-result" aria-live="polite">
        {error && <Alert type="error" showIcon title="执行失败" description={error} />}
        {!result && !error && (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="运行结果会显示在这里" />
        )}
        {result && meta && (
          <>
            <div className="sbx-result-head">
              <Tag color={meta.color}>{meta.label}</Tag>
              <span>{formatDuration(result.durationMs)}</span>
              <span className="sbx-muted">CPU {formatDuration(result.cpuMs)} · 内存峰值 {formatBytes(result.maxRssKb * 1024)}</span>
              {result.usage.bytes != null && <span className="sbx-muted">工作区 {formatBytes(result.usage.bytes)}</span>}
            </div>
            {result.message && <Alert className="sbx-gap" type={result.status === "ok" ? "info" : "warning"} showIcon title={result.message} />}
            <OutputBlock label={`输出${result.stdoutTruncated ? "（已截断）" : ""}`} text={result.stdout} />
            <OutputBlock label={`错误${result.stderrTruncated ? "（已截断）" : ""}`} text={result.stderr} tone="error" />
            {!result.stdout && !result.stderr && !result.files.length && <p className="sbx-muted">没有输出。</p>}
            <RunFiles workspace={result.workspace} files={result.files} />
            {result.filesTruncated && <p className="sbx-muted">产物太多，只列出了一部分。</p>}
            <Button
              type="link"
              size="small"
              onClick={() => {
                void navigator.clipboard?.writeText(result.runId).then(() => message.success("已复制运行 ID"));
              }}
            >运行 ID {result.runId}</Button>
          </>
        )}
      </div>
    </div>
  );
}
