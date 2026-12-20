import { Alert, Button, Card, Flex, Image, Popconfirm, Tag, Typography } from "antd";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "./api";
import { formatEpoch } from "./time";
import { useApiQuery } from "./shared";

interface Access {
  botId: string;
  userId: string;
  directoryId: string | null;
  nickname: string | null;
  enrolled: boolean;
  startedAt: number;
  blockedAt: number | null;
  revoked: boolean;
  active: boolean;
}

interface AccessPage {
  enabled: boolean;
  pilot: boolean;
  stickerIntake: boolean;
  webLogin: boolean;
  agenda: boolean;
  items: Access[];
  hasMore: boolean;
}

interface ReviewItem {
  ref: string;
  name: string;
  tags: string[];
}

interface StickerReview {
  base: string;
  items: ReviewItem[];
}

const stickerPath = (row: Access) => `/telegram-private-access/${row.botId}/${row.userId}/stickers`;

export default function TelegramPrivateAccess({ directoryId }: { directoryId?: string }): React.JSX.Element {
  const [page, setPage] = useState(directoryId ? 1 : 0);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(false);
  const [review, setReview] = useState<StickerReview | null>(null);
  const [reviewError, setReviewError] = useState(false);
  const query = useApiQuery({
    queryKey: ["telegram-private-access", directoryId, page],
    keepPreviousData: false,
    invalidation: { resources: ["telegram_private_access"] },
    fetcher: async (signal) => {
      if (!page) return null;
      const scope = directoryId ? "&directoryId=" + encodeURIComponent(directoryId) : "";
      return (await api<AccessPage>(`/telegram-private-access?page=${page}${scope}`, { signal })).data;
    },
  });
  const data = query.data;
  const busy = working || (page > 0 && (query.loading || query.refreshing));

  function load(next: number) {
    setError(false);
    setReview(null);
    setReviewError(false);
    if (page === next) query.reload();
    else setPage(next);
  }

  async function toggle(row: Access): Promise<void> {
    setWorking(true);
    setError(false);
    setReview(null);
    try {
      const url = `/telegram-private-access/${row.botId}/${row.userId}`;
      await api(url, {
        method: "PATCH", body: JSON.stringify({ revoked: !row.revoked }),
      });
      query.reload();
    } catch {
      setError(true);
    } finally {
      setWorking(false);
    }
  }

  async function openReview(row: Access): Promise<void> {
    const base = stickerPath(row);
    setReview(null);
    setReviewError(false);
    setWorking(true);
    try {
      const { data: result } = await api<{ items: ReviewItem[] }>(base);
      setReview({ base, items: result.items });
    } catch {
      setReviewError(true);
    } finally {
      setWorking(false);
    }
  }

  async function approveSticker(current: StickerReview, item: ReviewItem): Promise<void> {
    setReviewError(false);
    setWorking(true);
    try {
      await api(`${current.base}/${item.ref}/approve`, { method: "POST" });
      setReview((previous) => previous && previous.base === current.base
        ? { ...previous, items: previous.items.filter((row) => row.ref !== item.ref) }
        : previous);
    } catch {
      setReviewError(true);
    } finally {
      setWorking(false);
    }
  }

  return (
    <Card title="Telegram 私聊开通">
      <Flex vertical gap="small">
        {(error || query.error) && <Alert type="error" title="暂时无法读取或修改私聊记录。" />}
        <Button loading={busy} onClick={() => load(page || 1)}>{page ? "刷新开通记录" : "查看 /start 用户"}</Button>
        {data && <>
          <Flex wrap gap="small">
            <Tag color={data.enabled ? "blue" : "default"}>{data.enabled ? "需要 /start" : "无需 /start"}</Tag>
            <Tag color={data.pilot ? "green" : "default"}>私聊 Agent {data.pilot ? "已启用" : "未就绪"}</Tag>
            <Tag color={data.webLogin ? "green" : "default"}>网页登录{data.webLogin ? "已开放" : "未开放"}</Tag>
          </Flex>
          <details className="access-guide">
            <summary>私聊接入与身份登记</summary>
            <p>用户私聊 Bot 发送 <code>/start</code> 后可在此管理开通记录。网页登录还需启用私聊 Agent、登记身份并配置 HTTPS 访问地址。</p>
            <p>仅在用户同意并核对档案后，将其登记信息加入部署环境的 <code>YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT</code>，设置 <code>YAWN_TELEGRAM_PRIVATE_PILOT=1</code> 并重启。</p>
            <p>{data.agenda ? "已配置私聊日程目录。" : "要使用日程，请把 YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT 指向已有的独立目录。"}</p>
            <Link to="/environment?env.q=WEBUI_PUBLIC_URL">查看网页登录地址配置 ↗</Link>
          </details>
          {!data.enabled && <Alert type="info" title="当前未要求先发送 /start。历史撤销记录不会阻止私聊。" />}
          {!data.items.length && <Typography.Text>还没有开通记录。</Typography.Text>}
          {data.items.map((row) => <Card size="small" key={`${row.botId}:${row.userId}`}>
            <Flex align="center" gap="small" wrap>
              {row.directoryId && !directoryId
                ? <Link to={`/users?users.platform=telegram&user=${row.directoryId}&user.tab=private`}>{row.nickname || "用户档案"} ↗</Link>
                : <strong>{row.nickname || "Telegram"}</strong>}
              <Tag color={row.active ? "green" : "default"}>{row.revoked ? "已撤销" : row.active ? "已开通" : "需重新 /start"}</Tag>
              {row.enrolled && <Tag color="blue">Agent 已登记</Tag>}
            </Flex>
            <Typography.Paragraph type="secondary">Bot {row.botId} · 用户 {row.userId}<br />
              {row.startedAt && <>开通于 {formatEpoch(row.startedAt)}</>}
              {row.blockedAt && row.blockedAt >= row.startedAt && <> · 已于 {formatEpoch(row.blockedAt)} 屏蔽</>}
            </Typography.Paragraph>
            <Flex gap="small" wrap>
              {row.active && row.directoryId && !row.enrolled && <Typography.Text
                copyable={{ text: [row.botId, row.userId, row.directoryId].join(":"), tooltips: ["复制此账号的登记信息", "已复制"] }}>
                复制登记信息
              </Typography.Text>}
              {data.enabled && <Popconfirm title={row.revoked ? "解除管理员撤销？" : "撤销该用户对这个 Bot 的私聊权限？"}
                description={row.revoked ? "用户需要重新登录网页。" : "将同时作废该私聊的网页登录码和已登录会话。"}
                onConfirm={() => toggle(row)} okText="确认" cancelText="取消">
                <Button danger={!row.revoked} disabled={busy}>{row.revoked ? "解除撤销" : "撤销"}</Button>
              </Popconfirm>}
              {data.stickerIntake && row.active && row.enrolled && <Button disabled={busy} onClick={() => void openReview(row)}>审核表情</Button>}
            </Flex>
          </Card>)}
          {(page > 1 || data.hasMore) && <Flex gap="small">
            <Button disabled={busy || page <= 1} onClick={() => void load(page - 1)}>上一页</Button>
            <Button disabled={busy || !data.hasMore} onClick={() => void load(page + 1)}>下一页</Button>
          </Flex>}
        </>}
        {reviewError && <Alert type="error" title="暂时不能审核该账户的 Telegram 表情。" />}
        {review && data?.items.some((row) => row.active && row.enrolled && review.base === stickerPath(row)) && <Card size="small" title="Telegram 私聊表情 · 待审核">
          <Flex vertical gap="small">
            {!review.items.length && <Typography.Text>没有待审核的表情。</Typography.Text>}
            {review.items.map((item) => <Flex key={item.ref} align="center" gap="small" wrap>
              <Image width={72} src={`/webui/api/v1${review.base}/${item.ref}`} alt={item.name} />
              <Typography.Text>{item.name}{item.tags.length ? ` · ${item.tags.join("、")}` : ""}</Typography.Text>
              <Popconfirm title="批准此表情进入该用户的 Telegram 私聊库？"
                onConfirm={() => approveSticker(review, item)} okText="批准" cancelText="取消">
                <Button disabled={busy}>批准表情</Button>
              </Popconfirm>
            </Flex>)}
          </Flex>
        </Card>}
      </Flex>
    </Card>
  );
}
