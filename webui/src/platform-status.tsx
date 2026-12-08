import { Alert, Card, Flex, Spin, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { api } from "./api";
import { AdminEmpty, PageHeader } from "./shared";
import TelegramPrivateAccess from "./telegram-private-access";
import TelegramSettings from "./telegram-settings";
import TelegramCapabilities from "./telegram-capabilities";

const platformNames = { qq: "QQ", telegram: "Telegram" };
const modeNames = { reverse_ws: "反向 WebSocket", polling: "长轮询", webhook: "Webhook", unknown: "未知" };

interface PlatformBot {
  account: string;
  mode: keyof typeof modeNames;
  privacyMode?: string;
  groupAdmin?: string;
}

interface PlatformStatus {
  platform: keyof typeof platformNames;
  enabled: boolean;
  online: boolean;
  bots: PlatformBot[];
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

function privacyHint(code: unknown): string | undefined {
  switch (code) {
    case "disabled": return "隐私模式已关闭。";
    case "enabled": return "隐私模式已开启，Bot 可能收不到普通群消息。如需接收，请在 BotFather 中关闭隐私模式。";
    case "unknown": return "未能确认隐私模式，请在 BotFather 中查看。";
  }
}

function groupAdminHint(code: unknown): string | undefined {
  switch (code) {
    case "admin": return "Bot 是目标群的管理员。";
    case "not_admin": return "Bot 不是目标群的管理员。如需管理群组，请在群设置中授予所需权限。";
    case "not_configured": return "未配置自检目标群，已跳过管理员检查。";
    case "unknown": return "未能确认 Bot 在目标群中的管理员身份。";
  }
}

function StartupCheck({ bot }: { bot: PlatformBot }): React.JSX.Element | null {
  const privacy = privacyHint(bot.privacyMode);
  const group = groupAdminHint(bot.groupAdmin);
  if (!privacy && !group) return null;
  return <div>
    <Typography.Text type="secondary">启动自检（非实时）</Typography.Text>
    {privacy && <div>{privacy}</div>}
    {group && <div>{group}</div>}
  </div>;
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
                {row.platform === "telegram" && <StartupCheck bot={bot} />}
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
      <TelegramCapabilities />
      <TelegramPrivateAccess />
    </Flex>
  );
}
