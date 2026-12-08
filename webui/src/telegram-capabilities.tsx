import { Alert, Button, Card, Flex, InputNumber, Switch, Typography } from "antd";
import { useCallback, useState } from "react";
import { api, ApiError } from "./api";
import { QueryErrorAlert, useApiQuery, useUnsavedChanges } from "./shared";
import type { EnvironmentEntry, EnvironmentPatchResult, EnvironmentSnapshot } from "./types";

const FIELDS = [
  ["DEEPSEEK_TELEGRAM_GROUP", "群聊使用 DeepSeek 模型", "true"],
  ["DEEPSEEK_TELEGRAM_PRIVATE", "私聊使用 DeepSeek 模型", "true"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_DOCUMENTS", "私聊文档", "1"],
  ["DEEPSEEK_TELEGRAM_DOCUMENTS", "DeepSeek 私聊文档摘录", "true"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_VISION", "私聊图片识别", "1"],
  ["DEEPSEEK_TELEGRAM_ASR", "私聊语音转写", "true"],
  ["DEEPSEEK_TELEGRAM_TTS", "私聊语音输出", "true"],
  ["YAWN_TELEGRAM_PRIVATE_STICKER_INTAKE", "私聊收集表情包", "1"],
  ["YAWN_TELEGRAM_PRIVATE_AUTO_STICKER", "私聊自动选表情", "1"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_INBOX", "私聊接收沙箱文件", "1"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_TOOLS", "私聊沙箱文件工具", "1"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_EXECUTION", "私聊沙箱离线执行", "1"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_OFFERS", "私聊主动提议", "1"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_TASKS", "私聊后台任务", "1"],
  ["YAWN_TELEGRAM_PRIVATE_PILOT_GROUP_RELAY", "私聊确认后转告到群", "1"],
  ["TELEGRAM_GROUP_AGENT_DIALOGUE", "群聊 Agent", "1"],
  ["TELEGRAM_GROUP_AGENT_CONTEXT", "群聊文本上下文", "1"],
  ["TELEGRAM_GROUP_AGENT_READ_TOOLS", "群资料只读查询", "1"],
  ["TELEGRAM_GROUP_AGENT_CHECKIN_TOOLS", "群签到和好感", "1"],
  ["TELEGRAM_GROUP_AGENT_PROFILE_TOOLS", "本群画像和关系工具", "1"],
  ["TELEGRAM_GROUP_AGENT_WEB_TOOLS", "群网页检索", "1"],
  ["TELEGRAM_GROUP_AGENT_SCHEDULE_TOOLS", "本群定时提醒", "1"],
  ["TELEGRAM_GROUP_AGENT_STICKERS", "本群表情检索与按请求发送", "1"],
  ["TELEGRAM_GROUP_AGENT_SANDBOX", "本群离线虚拟电脑查看", "1"],
  ["TELEGRAM_GROUP_MANAGE", "群管代办（本人确认）", "1"],
  ["TELEGRAM_GROUP_AGENT_ACTIVE_INTERJECTION", "群聊主动插话", "1"],
  ["TELEGRAM_GROUP_AGENT_SHORT_CONVERSATION", "群聊短会话续聊", "1"],
] as const;
const SEARCH = "YAWN_TELEGRAM_PRIVATE_PILOT_WEB_DAILY";
const KEYS: ReadonlySet<string> = new Set([...FIELDS.map(([key]) => key), SEARCH]);

function usable(entry: EnvironmentEntry): boolean {
  return KEYS.has(entry.key) && !entry.secret;
}

function CapabilityEditor(): React.JSX.Element {
  const load = useCallback(async () => {
    const { data } = await api<EnvironmentSnapshot>("/environment");
    return { version: data.version, entries: data.entries.filter(usable), pendingRestart: data.pendingRestart };
  }, []);
  const query = useApiQuery(load);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [notice, setNotice] = useState<{ type: "error" | "success"; text: string } | null>(null);
  const entries = new Map(query.data?.entries.map((entry) => [entry.key, entry]));
  const pending = Object.entries(draft).filter(([key, value]) => {
    const entry = entries.get(key);
    return entry && !entry.overridden && value !== (entry.value ?? entry.defaultValue);
  });
  useUnsavedChanges(Object.keys(draft).length > 0);
  const disabled = saving || query.loading || conflict;

  function change(entry: EnvironmentEntry, value: string): void {
    setDraft((current) => {
      const next = { ...current };
      if (value === (entry.value ?? entry.defaultValue)) delete next[entry.key];
      else next[entry.key] = value;
      return next;
    });
  }

  async function save(): Promise<void> {
    if (!query.data || disabled || !pending.length) return;
    setSaving(true);
    setNotice(null);
    try {
      await api<EnvironmentPatchResult>("/environment", {
        method: "PATCH",
        body: JSON.stringify({ version: query.data.version, changes: pending.map(([key, value]) => ({ key, value })) }),
      });
      setDraft({});
      setNotice({ type: "success", text: "已保存；重启 YawnBot 后生效。本页不会触发重启。" });
      query.reload();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setConflict(true);
        setNotice({ type: "error", text: "配置已被其他操作修改，请重新读取设置后再保存。" });
      } else {
        setNotice({ type: "error", text: "未能保存能力开关；没有触发重启。" });
      }
    } finally {
      setSaving(false);
    }
  }

  if (query.error) return <QueryErrorAlert error={query.error} onRetry={query.reload} />;
  if (!query.data) return <Typography.Text>正在读取 Telegram 能力开关…</Typography.Text>;
  const search = entries.get(SEARCH);
  return <Flex vertical gap="small">
    {query.data.pendingRestart && <Alert type="warning" title="已保存的配置待重启" />}
    {notice && <Alert type={notice.type} title={notice.text} />}
    {FIELDS.map(([key, label, on]) => {
      const entry = entries.get(key);
      if (!entry) return null;
      const value = draft[key] ?? entry.value ?? entry.defaultValue;
      const checked = on === "1" ? value === on : ["true", "1", "yes", "on"].includes(value?.toLowerCase() ?? "");
      return <Flex key={key} gap="small" align="center" wrap>
        <Switch aria-label={label} checked={checked} disabled={disabled || entry.overridden}
          onChange={(enabled) => change(entry, enabled ? on : on === "1" ? "0" : "false")} />
        <Typography.Text>{label}</Typography.Text>
        {key === "DEEPSEEK_TELEGRAM_DOCUMENTS" && <Typography.Text type="secondary">只在使用 DeepSeek 对话路由时适用。另需开启私聊文档，只传本地摘录。</Typography.Text>}
        {key === "YAWN_TELEGRAM_PRIVATE_PILOT_SANDBOX_EXECUTION" && <Typography.Text type="secondary">另需启用沙箱文件工具，并通过既有授权和离线环境自检。</Typography.Text>}
        {key === "YAWN_TELEGRAM_PRIVATE_PILOT_TASKS" && <Typography.Text type="secondary">另需配置隔离任务目录并开启原任务服务；只支持本人确认的本地预设。</Typography.Text>}
        {entry.overridden && <Typography.Text type="secondary">由部署环境控制</Typography.Text>}
      </Flex>;
    })}
    {search && <Flex align="center" gap="small" wrap>
      <label htmlFor="telegram-web-budget">私聊网页搜索每日次数（0 关闭）</label>
      <InputNumber id="telegram-web-budget" min={0} max={100} precision={0}
        value={Number(draft[SEARCH] ?? search.value ?? search.defaultValue ?? "0")}
        disabled={disabled || search.overridden}
        onChange={(value) => { if (value !== null && Number.isInteger(value) && value >= 0 && value <= 100) change(search, String(value)); }} />
      {search.overridden && <Typography.Text type="secondary">由部署环境控制</Typography.Text>}
    </Flex>}
    <Flex gap="small" wrap>
      <Button type="primary" disabled={disabled || !pending.length} onClick={() => void save()}>保存 Telegram 能力开关</Button>
      {conflict && <Button onClick={() => { setDraft({}); setConflict(false); setNotice(null); query.reload(); }}>舍弃草稿并重新读取</Button>}
    </Flex>
  </Flex>;
}

export default function TelegramCapabilities(): React.JSX.Element {
  const [open, setOpen] = useState(false);
  return <Card title="Telegram Agent 能力开关">
    <Flex vertical gap="small">
      <Typography.Paragraph>默认关闭。保存后重启 YawnBot 才生效，不会开放新的群或成员权限，也不改 QQ 设置。</Typography.Paragraph>
      {open ? <CapabilityEditor /> : <Button onClick={() => setOpen(true)}>打开 Telegram 能力开关</Button>}
    </Flex>
  </Card>;
}
