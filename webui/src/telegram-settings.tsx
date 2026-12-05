import { Alert, Button, Card, Flex, Input, Typography } from "antd";
import { useEffect, useState } from "react";
import { api, ApiError } from "./api";

interface Settings {
  version: string;
  tokenConfigured: boolean;
  proxyConfigured: boolean;
  editable: boolean;
  blockedReason: "override" | "multi_bot" | null;
  pendingRestart: boolean;
  restartSupported: boolean;
}

type Action = "disable" | "clearProxy";
type Change = { token?: string; proxy?: string; disable?: boolean; clearProxy?: boolean };
type Notice = { type: "error" | "success"; text: string };

function SettingsEditor({ data, onSave, onReload }: {
  data: Settings;
  onSave: (settings: Settings) => void;
  onReload: () => void;
}): React.JSX.Element {
  const [token, setToken] = useState("");
  const [proxy, setProxy] = useState("");
  const [confirm, setConfirm] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [conflict, setConflict] = useState(false);
  const readonly = busy || conflict || !data.editable;
  const changed = Boolean(token.trim() || proxy.trim());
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
      onSave(result.data);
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
          <Flex gap="small" wrap>
            <Button type="primary" disabled={readonly || !changed || !!confirm} onClick={() => void save({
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
        <Typography.Paragraph>此表单仅管理单 Bot 长轮询。启用前先在 DRIVER 中配置 +~httpx；Webhook 和机器人列表仍由部署端管理。</Typography.Paragraph>
        {open ? <SettingsPanel /> : <Button onClick={() => setOpen(true)}>打开单 Bot 设置</Button>}
      </Flex>
    </Card>
  );
}
