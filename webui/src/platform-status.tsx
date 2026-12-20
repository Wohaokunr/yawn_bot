import { ApiOutlined, QqOutlined, SendOutlined, SettingOutlined } from "@ant-design/icons";
import { Alert, Button, Card, Flex, Spin, Tag, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "./api";
import { PlatformMode } from "./deployment";
import { AdminEmpty, PageHeader, useApiQuery } from "./shared";
import TelegramPrivateAccess from "./telegram-private-access";
import TelegramSettings from "./telegram-settings";
import TelegramCapabilities from "./telegram-capabilities";
import type { PlatformStatus, PlatformBot } from "./types";
import { platformName, platformScope, scopeLink, useWorkspace } from "./workspace";
import "./platform-status.css";

const modeNames = { reverse_ws: "反向 WebSocket", polling: "长轮询", webhook: "Webhook", unknown: "未知" };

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


function PlatformCard({ row }: { row: PlatformStatus }) {
  const qq = row.platform === "qq";
  const telegram = row.platform === "telegram";
  return <section className="connection-card">
    <header>
      <span className="connection-symbol">{qq ? <QqOutlined /> : telegram ? <SendOutlined /> : <ApiOutlined />}</span>
      <div><h2>{platformName(row.platform)}</h2><small>平台配置：{row.enabled ? "已启用" : "未启用"}</small></div>
      <Tag color={row.online ? "success" : "default"}>{row.online ? "在线" : "离线"}</Tag>
    </header>
    {row.bots.length ? (
      <ul>
        {row.bots.map((bot, i) => (
          <li key={i}>
            {qq || telegram ? <>
              {qq ? "QQ 号" : "Telegram 用户名"}：{accountLabel(row.platform, bot.account)} · 连接方式：{modeNames[bot.mode] ?? "未知"}
              {telegram && <StartupCheck bot={bot} />}
            </> : "已连接的 Bot " + (i + 1)}
          </li>
        ))}
      </ul>
    ) : <p>当前没有已连接的 Bot。</p>}
    {row.lastError && (telegram
      ? <Alert type="warning" title={"最近一次连接异常：" + telegramErrorLabel(row.lastError)}
        description="这是本次启动以来最近一次记录的异常，不代表连接现在仍有故障。" />
      : <Alert type="warning" title="最近连接出现异常，请检查平台运行状态。" />)}
    {(qq || telegram) && <footer>
      <Link to={scopeLink("/groups", row.platform)}>群组管理 ↗</Link>
      <Link to={scopeLink("/users", row.platform)}>用户目录 ↗</Link>
      <Link to={scopeLink("/overview", row.platform)}>查看活动 ↗</Link>
      {qq && <Link to="/environment?env.q=ONEBOT_V11">连接参数 ↗</Link>}
    </footer>}
  </section>;
}

export default function PlatformStatusPage() {
  const [params, setParams] = useSearchParams();
  const { platforms } = useWorkspace();
  const manage = params.get("manage") === "1";
  const scope = platformScope(platforms, params.get("platform"));
  const query = useApiQuery({
    queryKey: ["platform-status"],
    fetcher: (signal) => api<{ platforms: PlatformStatus[] }>("/platform-status", { signal }).then((r) => r.data.platforms),
  });
  const rows = query.data?.filter(({ platform }) => {
    if (platform === "qq" || platform === "telegram") return !scope || platform === scope;
    return !scope || platforms?.length === 1;
  });
  function select(field: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(field, value);
    else next.delete(field);
    setParams(next);
  }
  return <div className="connections">
    <PageHeader title="平台连接" subtitle="查看账号、检查连接，或切换下次启动时使用的平台。"
      onRefresh={query.reload} refreshing={query.loading || query.refreshing}
      extra={<Button icon={<SettingOutlined aria-hidden />} aria-expanded={manage} onClick={() => select("manage", manage ? "" : "1")}>
        {manage ? "收起接入设置" : "管理平台接入"}
      </Button>} />
    {manage && <Card title="接入模式"><PlatformMode /></Card>}
    {platforms && platforms.length > 1 && <div className="connection-filter" aria-label="按平台筛选">
      {["", ...platforms].map((value) => <button key={value} type="button" aria-pressed={scope === value}
        onClick={() => select("platform", value)}>{platformName(value) || "全部平台"}</button>)}
    </div>}
    {query.loading && <Flex align="center" gap="small" role="status"><Spin size="small" />正在读取平台状态…</Flex>}
    {query.error && <Alert showIcon type="error" title="未能读取平台状态，请刷新重试。" />}
    {rows && (rows.length ? <div className="connection-grid">
      {rows.map((row) => <PlatformCard key={row.platform} row={row} />)}
    </div> : <AdminEmpty description="暂无平台状态" />)}
    {rows && <div className="connection-tools" hidden={!manage && !rows.some((row) => row.platform === "telegram")}>
      <TelegramSettings />
      <TelegramCapabilities />
      <TelegramPrivateAccess />
    </div>}
  </div>;
}
