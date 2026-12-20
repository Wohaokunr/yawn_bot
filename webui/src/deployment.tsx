import { Alert, Button, Flex, Input, Radio, Spin, Typography } from "antd";
import { Link } from "react-router-dom";
import { useState } from "react";
import { api, ApiError } from "./api";
import type { GameId, Platform } from "./auth-session";
import { QueryErrorAlert, useApiQuery, useEntityRefresh, useUnsavedChanges } from "./shared";

type Mode = Platform | "auto" | "both";
export interface Pack {
  id: GameId;
  name: string;
  key: string;
  state: "loaded" | "disabled" | "missing" | "failed";
  enabled: boolean;
  selected: boolean;
  locked: boolean;
}
interface Deployment {
  version: string;
  mode: Mode;
  selectedMode: Mode;
  locked: boolean;
  games: Pack[];
  qq: { token: boolean; tokenLocked: boolean; ws: boolean; api: boolean };
  httpClient: boolean;
  suggestedDriver: string | null;
}

// 同页的三个编辑器共享配置版本。只通知其它编辑器刷新各自的脱敏数据。
export function notifyConfigChange(resource: "deployment" | "telegram-settings" | "telegram-capabilities") {
  window.dispatchEvent(new CustomEvent("yawnbot-entity-changed", { detail: { resource } }));
}

/** 部署页和游戏中心都使用环境配置的乐观锁。只有启动报告能改变当前运行状态。 */
export function useDeployment() {
  const query = useApiQuery({
    queryKey: ["deployment"],
    fetcher: (signal) => api<Deployment>("/deployment", { signal }).then((r) => r.data),
  });
  useEntityRefresh(query.reload, { resources: ["telegram-settings", "telegram-capabilities"] });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  async function change(key: string, value: string) {
    if (saving || !query.data || query.refreshing) return;
    setSaving(true);
    setError("");
    try {
      await api("/environment", {
        method: "PATCH", body: JSON.stringify({ version: query.data.version, changes: [{ key, value }] }),
      });
      notifyConfigChange("deployment");
      query.reload();
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setError("配置已经变化，已重新读取。请核对后再提交。");
        query.reload();
      } else {
        setError(e instanceof ApiError ? e.message : "保存失败，请稍后再试。");
      }
    } finally {
      setSaving(false);
    }
  }
  return {
    ...query, change, busy: saving || query.refreshing,
    feedback: query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} />
      : error ? <Alert type="warning" title={error} /> : null,
  };
}

const modes = {
  auto: { label: "自动识别", hint: "监听 QQ 反向连接，根据配置与在线账号显示已接入的平台。" },
  qq: { label: "仅 QQ", hint: "只注册 OneBot v11，保留 Telegram 配置和历史。" },
  telegram: { label: "仅 Telegram", hint: "只注册 Telegram。QQ 个人登录和依赖 QQ 的游戏将停用。" },
  both: { label: "双平台", hint: "同时注册两个适配器，即使其中一个断开，也保留它的管理入口。" },
};

export function PlatformMode() {
  const { data, busy, feedback, change } = useDeployment();
  const [selection, setSelection] = useState<Mode>();
  const [token, setToken] = useState("");
  const [notice, setNotice] = useState("");
  useUnsavedChanges(!!token || (!!selection && selection !== data?.selectedMode));
  if (!data) return feedback ?? <Spin />;
  const next = selection ?? data.selectedMode;
  const pending = data.mode !== data.selectedMode;
  return <Flex vertical gap={14} className="mode-panel">
    <Typography.Text>本次启动使用 <b>{modes[data.mode].label}</b>。切换模式会改变可用的适配器和登录方式，保留已有数据。</Typography.Text>
    <Radio.Group optionType="button" buttonStyle="solid" value={next} disabled={busy || data.locked} aria-label="平台接入模式"
      onChange={(e) => { setSelection(e.target.value); setNotice(""); }}
      options={Object.entries(modes).map(([value, item]) => ({ label: item.label, value }))} />
    <div>{modes[next]?.hint ?? "请选择一个有效的接入模式。"}</div>
    {(next !== "telegram" || token) && <section className="qq-setup">
      <Flex gap="small" justify="space-between" align="center" wrap>
        <b>QQ · OneBot v11</b>
        <Link to="/environment?env.q=ONEBOT_V11">高级连接参数 ↗</Link>
      </Flex>
      <Flex gap="small" wrap>
        <span>访问令牌{data.qq.token ? "已设置" : "未设置"}</span>
        {data.qq.ws && <span>已配置正向 WS</span>}
        {data.qq.api && <span>已配置 HTTP API</span>}
      </Flex>
      <div>反向连接使用 <code>/onebot/v11/ws</code>。请在 OneBot 客户端设置相同的令牌。</div>
      {data.qq.tokenLocked ? <Typography.Text type="secondary">令牌由部署环境管理。</Typography.Text> :
        <form className="qq-credential" onSubmit={async (e) => {
          e.preventDefault();
          if (!token.trim() || busy) return;
          setNotice("");
          if (await change("ONEBOT_V11_ACCESS_TOKEN", token.trim())) {
            setToken("");
            setNotice("已更新 QQ 令牌。请同步修改 OneBot 客户端，在重启后重新连接。");
          }
        }}>
          <Input.Password aria-label="新的 OneBot 令牌" value={token} autoComplete="new-password"
            placeholder={data.qq.token ? "输入新令牌以替换现有令牌" : "输入 OneBot 访问令牌"} disabled={busy}
            onChange={(e) => setToken(e.target.value)} />
          <Button htmlType="submit" disabled={busy || !token.trim()}>保存令牌</Button>
        </form>}
    </section>}
    {next !== "qq" && !data.httpClient && <Alert showIcon type="warning"
      title="请检查 Telegram 所需的 HTTP 客户端"
      description={data.suggestedDriver
        ? <Flex vertical align="flex-start" gap={8}>
            <span>现有驱动缺少 HTTP 客户端。可改为 <code>{data.suggestedDriver}</code>，保存后再填写 Telegram 令牌。</span>
            <Button disabled={busy} onClick={async () => {
              if (data.suggestedDriver && await change("DRIVER", data.suggestedDriver)) setNotice("驱动已保存。现在可以配置 Telegram，重启后生效。");
            }}>补齐 HTTP 客户端</Button>
          </Flex>
        : <>请核对部署端的 <Link to="/environment?env.q=DRIVER">DRIVER 设置</Link>，确认驱动支持 HTTP 请求。</>} />}
    {notice && <Alert type="success" role="status" title={notice} closable onClose={() => setNotice("")} />}
    {pending && <Alert type="info" showIcon title={`已保存，重启后使用「${modes[data.selectedMode]?.label}」`} />}
    {feedback}
    {data.locked ? <Typography.Text type="secondary">YAWN_PLATFORMS 由部署环境指定，请从配置来源修改。</Typography.Text> :
      <Flex gap="small" wrap>
        <Button type="primary" loading={busy} disabled={next === data.selectedMode} onClick={async () => {
          if (await change("YAWN_PLATFORMS", next)) setSelection(undefined);
        }}>保存接入模式</Button>
        {pending && <Button disabled={busy} onClick={() => { setSelection(undefined); void change("YAWN_PLATFORMS", data.mode); }}>撤销待生效修改</Button>}
      </Flex>}
    <Typography.Text type="secondary">保存不会重启服务。先检查连接参数，确认没有进行中的对局后再重启。</Typography.Text>
  </Flex>;
}
