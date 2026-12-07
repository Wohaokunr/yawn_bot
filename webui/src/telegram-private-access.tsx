import { Alert, Button, Card, Flex, Popconfirm, Typography } from "antd";
import { useState } from "react";
import { api } from "./api";

interface Access {
  botId: string;
  userId: string;
  startedAt: number;
  blockedAt: number | null;
  revoked: boolean;
  active: boolean;
}

interface AccessPage {
  enabled: boolean;
  items: Access[];
  hasMore: boolean;
}

export default function TelegramPrivateAccess(): React.JSX.Element {
  const [data, setData] = useState<AccessPage | null>(null);
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);

  async function load(next: number): Promise<void> {
    setBusy(true);
    setError(false);
    try {
      const result = await api<AccessPage>(`/telegram-private-access?page=${next}`);
      setData(result.data);
      setPage(next);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  async function toggle(row: Access): Promise<void> {
    setBusy(true);
    setError(false);
    try {
      const url = `/telegram-private-access/${row.botId}/${row.userId}`;
      const { data: result } = await api<Access>(url, {
        method: "PATCH", body: JSON.stringify({ revoked: !row.revoked }),
      });
      setData((current) => current && {
        ...current,
        items: current.items.map((item) => item === row ? result : item),
      });
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="Telegram 私聊开通">
      <Flex vertical gap="small">
        {error && <Alert type="error" title="暂时无法读取或修改私聊记录。" />}
        <Button loading={busy} onClick={() => void load(page)}>查看 /start 用户</Button>
        {data && <>
          <Typography.Text>要求先 /start：{data.enabled ? "已开启" : "未开启"}</Typography.Text>
          {!data.items.length && <Typography.Text>还没有开通记录。</Typography.Text>}
          {data.items.map((row) => <Flex key={`${row.botId}:${row.userId}`} align="center" gap="small" wrap>
            <Typography.Text>
              Bot {row.botId} · 用户 {row.userId} · {row.revoked ? "已撤销" : row.active ? "已开通" : "需重新 /start"}
            </Typography.Text>
            <Popconfirm title={row.revoked ? "解除管理员撤销？" : "撤销该用户的私聊权限？"}
              onConfirm={() => toggle(row)} okText="确认" cancelText="取消">
              <Button danger={!row.revoked} disabled={busy}>{row.revoked ? "解除撤销" : "撤销"}</Button>
            </Popconfirm>
          </Flex>)}
          <Flex gap="small">
            <Button disabled={busy || page <= 1} onClick={() => void load(page - 1)}>上一页</Button>
            <Button disabled={busy || !data.hasMore} onClick={() => void load(page + 1)}>下一页</Button>
          </Flex>
        </>}
      </Flex>
    </Card>
  );
}
