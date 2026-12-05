import { Alert, Card, Flex, Spin, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { api } from "./api";
import { AdminEmpty, PageHeader } from "./shared";
import TelegramSettings from "./telegram-settings";

const platformNames = { qq: "QQ", telegram: "Telegram" };
const modeNames = { reverse_ws: "反向 WebSocket", polling: "长轮询", webhook: "Webhook", unknown: "未知" };

interface PlatformStatus {
  platform: keyof typeof platformNames;
  enabled: boolean;
  online: boolean;
  bots: { account: string; mode: keyof typeof modeNames }[];
  lastError: string | null;
}

type Status = { kind: "loading" | "error" } | { kind: "ready"; platforms: PlatformStatus[] };

function accountLabel(platform: PlatformStatus["platform"], account: string): string {
  // Accept only a public account identifier, never an adapter URL or token.
  const format = platform === "qq" ? /^[1-9][0-9]{0,19}$/ : /^[a-z][a-z0-9_]{4,31}$/i;
  return format.test(account) ? account : "未知";
}

// Enum values are a presentation contract. Never render a server-provided error string.
function telegramErrorLabel(code: unknown): string {
  switch (code) {
    case "transport_error": return "网络连接失败";
    case "credentials_rejected": return "Telegram 拒绝了连接凭据";
    case "polling_conflict": return "长轮询请求发生冲突";
    case "upstream_error": return "Telegram 服务返回异常";
    default: return "未识别的连接异常";
  }
}

function PlatformCard({ row }: { row: PlatformStatus }): React.JSX.Element {
  return (
    <Card title={platformNames[row.platform]} extra={<Tag color={row.online ? "success" : "default"}>{row.online ? "在线" : "离线"}</Tag>}>
      <Flex vertical gap="small">
        <Typography.Text>平台配置：{row.enabled ? "已启用" : "未启用"}</Typography.Text>
        {row.bots.length ? (
          <ul>
            {row.bots.map((bot, i) => (
              <li key={`${bot.account}:${i}`}>
                {row.platform === "qq" ? "QQ 号" : "Telegram 用户名"}：{accountLabel(row.platform, bot.account)} · 连接方式：{modeNames[bot.mode] ?? "未知"}
              </li>
            ))}
          </ul>
        ) : <Typography.Text type="secondary">当前没有已连接的 Bot。</Typography.Text>}
        {Boolean(row.lastError) && (row.platform === "telegram"
          ? <Alert type="warning" title={`最近一次连接异常：${telegramErrorLabel(row.lastError)}`}
            description="这是本次启动以来最近一次记录的异常，不代表连接现在仍有故障。" />
          : <Alert type="warning" title="最近连接出现异常，请检查平台运行状态。" />)}
      </Flex>
    </Card>
  );
}

export default function PlatformStatusPage(): React.JSX.Element {
  const [revision, setRevision] = useState(0);
  const [status, setStatus] = useState<Status>({ kind: "loading" });
  useEffect(() => {
    const controller = new AbortController();
    setStatus({ kind: "loading" });
    api<{ platforms: PlatformStatus[] }>("/platform-status", { signal: controller.signal })
      .then(({ data }) => {
        if (!controller.signal.aborted) setStatus({ kind: "ready", platforms: data.platforms });
      })
      .catch(() => {
        if (!controller.signal.aborted) setStatus({ kind: "error" });
      });
    return () => controller.abort();
  }, [revision]);

  return (
    <Flex vertical gap="middle">
      <PageHeader title="平台连接" subtitle="查看当前进程中的平台和 Bot 连接。刷新可重新读取状态，不会触发重连。"
        onRefresh={() => setRevision((n) => n + 1)} refreshing={status.kind === "loading"} />
      {status.kind === "loading" && <Flex align="center" gap="small" role="status"><Spin size="small" />正在读取平台状态…</Flex>}
      {status.kind === "error" && <Alert showIcon type="error" title="未能读取平台状态，请刷新重试。" />}
      {status.kind === "ready" && (status.platforms.length
        ? status.platforms.map((row) => <PlatformCard key={row.platform} row={row} />)
        : <AdminEmpty description="暂无平台状态" />)}
      <TelegramSettings />
    </Flex>
  );
}
