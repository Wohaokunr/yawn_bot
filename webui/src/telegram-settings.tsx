import { Alert, Button, Card, Flex, Input, Typography } from "antd";
import { useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { notifyConfigChange } from "./deployment";
import { useEntityRefresh, useUnsavedChanges } from "./shared";

type Mode = "polling" | "webhook";

interface Settings {
  mode: Mode;
  webhookAvailable: boolean;
  version: string;
  tokenConfigured: boolean;
  proxyConfigured: boolean;
  editable: boolean;
  blockedReason: "override" | "multi_bot" | null;
  pendingRestart: boolean;
  restartSupported: boolean;
}

type Action = "disable" | "clearProxy";
type Change = { mode?: Mode; token?: string; proxy?: string; disable?: boolean; clearProxy?: boolean };
type Notice = { type: "error" | "success"; text: string };

function SettingsEditor({ data, onSave, onReload }: {
  data: Settings;
  onSave: (settings: Settings) => void;
  onReload: () => void;
}): React.JSX.Element {
  const [token, setToken] = useState("");
  const [proxy, setProxy] = useState("");
  const [draftMode, setDraftMode] = useState<Mode | null>(null);
  const [confirm, setConfirm] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [conflict, setConflict] = useState(false);
  const readonly = busy || conflict || !data.editable;
  const mode = draftMode ?? data.mode;
  const modeChanged = mode !== data.mode;
  const changed = Boolean(token.trim() || proxy.trim() || modeChanged);
  useUnsavedChanges(changed);
  useEntityRefresh(() => {
    if (!changed && !busy && !confirm) onReload();
  }, { resources: ["deployment", "telegram-capabilities"] });
  const hasToken = token.trim() ? /^[1-9][0-9]*:[A-Za-z0-9_-]+$/.test(token.trim()) : data.tokenConfigured;
  const canSwitchToWebhook = data.webhookAvailable && hasToken;
  const invalidSwitch = modeChanged && mode === "webhook" && !canSwitchToWebhook;
  async function save(change: Change): Promise<void> {
    if (readonly) return;
    setBusy(true);
    setNotice(null);
    setConfirm(null);
    setToken("");
    setProxy("");
    try {
      const result = await api<Settings>("/telegram-settings", {
        method: "PATCH", body: JSON.stringify({ version: data.version, ...change }),
      });
      setDraftMode(null);
      onSave(result.data);
      notifyConfigChange("telegram-settings");
      setNotice({ type: "success", text: "配置已保存，重启后生效。当前连接未变更。" });
    } catch (reason) {
      const stale = reason instanceof ApiError && reason.status === 409;
      setConflict(stale);
      setNotice({ type: "error", text: stale
        ? "当前配置已变更或不可编辑。请重新读取设置。"
        : "未能保存设置，请检查输入后重新填写。" });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Flex vertical gap="small">
      <Typography.Text>单 Bot Token：{data.tokenConfigured ? "已配置" : "未配置"}；代理：{data.proxyConfigured ? "已配置" : "未配置"}。</Typography.Text>
      {data.pendingRestart && <Alert type="warning" title="配置待重启" description={data.restartSupported
        ? "可在「环境配置」页确认重启 YawnBot。此处不会自动重启。"
        : "当前部署不支持从管理台重启，请在服务器上手动重启 YawnBot。"} />}
      {notice && <Alert type={notice.type} title={notice.text} />}
      {!data.editable ? (
        <Alert type="info" title={data.blockedReason === "multi_bot"
          ? "启用了机器人列表配置，请在部署端维护；单 Bot 表单不可编辑。"
          : "连接设置受外部配置覆盖，请在部署端维护。"} />
      ) : (
        <>
          <Typography.Text type="secondary">Token 和代理都不回显。留空保留原值；填写 Token 可启用或更换单 Bot，需重启后生效。</Typography.Text>
          <label htmlFor="tg-settings-token">新 Bot Token</label>
          <Input id="tg-settings-token" type="password" autoComplete="new-password" spellCheck={false}
            value={token} disabled={readonly || !!confirm} onChange={(e) => setToken(e.target.value)} />
          <label htmlFor="tg-settings-proxy">新代理地址</label>
          <Input id="tg-settings-proxy" type="password" autoComplete="new-password" spellCheck={false}
            value={proxy} disabled={readonly || !!confirm} onChange={(e) => setProxy(e.target.value)} />
          <label htmlFor="tg-settings-mode">重启后使用的连接模式</label>
          <select id="tg-settings-mode" value={mode} disabled={readonly || !!confirm}
            onChange={(event) => {
              const next = event.target.value;
              if (next === "polling" || (next === "webhook" && canSwitchToWebhook)) setDraftMode(next);
            }}>
            <option value="polling">长轮询</option>
            <option value="webhook" disabled={!canSwitchToWebhook}>Webhook</option>
          </select>
          {!data.webhookAvailable
            ? <Typography.Text type="secondary">Webhook 不可用。请先在部署端准备可用的 HTTPS 回调地址和服务端驱动，本页不编辑或显示回调地址。</Typography.Text>
            : !hasToken && <Typography.Text type="secondary">要切换到 Webhook，请先填写有效格式的 Bot Token。</Typography.Text>}
          <Flex gap="small" wrap>
            <Button type="primary" disabled={readonly || !changed || invalidSwitch || !!confirm} onClick={() => void save({
              ...(modeChanged ? { mode } : {}),
              ...(token.trim() ? { token: token.trim() } : {}), ...(proxy.trim() ? { proxy: proxy.trim() } : {}),
            })}>保存连接设置</Button>
            <Button danger disabled={readonly || changed || !!confirm || !data.tokenConfigured} onClick={() => setConfirm("disable")}>停用单 Bot</Button>
            <Button disabled={readonly || changed || !!confirm || !data.proxyConfigured} onClick={() => setConfirm("clearProxy")}>清除代理</Button>
          </Flex>
          {confirm && <Alert type="warning" title={confirm === "disable"
            ? "清空 Token 后，这个单 Bot 将在重启后停用。"
            : "清除当前单 Bot 的代理配置？重启后生效。"}
          action={<Flex gap="small">
            <Button danger onClick={() => void save({ [confirm]: true })}>{confirm === "disable" ? "确认停用" : "确认清除"}</Button>
            <Button aria-label="取消" onClick={() => setConfirm(null)}>取消</Button>
          </Flex>} />}
        </>
      )}
      {(conflict || !data.editable) && <Button disabled={busy} onClick={onReload}>重新读取设置</Button>}
    </Flex>
  );
}

function SettingsPanel(): React.JSX.Element {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    api<Settings>("/telegram-settings", { signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setSettings(data); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [revision]);
  function reload(): void {
    setSettings(null);
    setError(false);
    setRevision((n) => n + 1);
  }
  if (error) return <Alert type="error" title="未能读取 Telegram 设置。" action={<Button onClick={reload}>重新读取设置</Button>} />;
  if (!settings) return <Typography.Text>正在读取 Telegram 设置…</Typography.Text>;
  return <SettingsEditor data={settings} onSave={setSettings} onReload={reload} />;
}

export default function TelegramSettings(): React.JSX.Element {
  const [open, setOpen] = useState(false);
  return (
    <Card title="Telegram 连接设置">
      <Flex vertical gap="small">
        <Typography.Paragraph>单 Bot 可选择长轮询或 Webhook，保存后需重启才会切换。可在「管理平台接入」检查 HTTP 客户端。回调地址与机器人列表由部署端管理。</Typography.Paragraph>
        {open ? <SettingsPanel /> : <Button onClick={() => setOpen(true)}>打开单 Bot 设置</Button>}
      </Flex>
    </Card>
  );
}
