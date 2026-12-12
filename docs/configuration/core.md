# Core、QQ / Telegram 与存储配置

## NoneBot / HTTP

| 变量 | 默认/示例 | 用途 |
| --- | --- | --- |
| `ENVIRONMENT` | `prod` | 选择 `.env.<environment>`。 |
| `DRIVER` | `~fastapi` | HTTP/FastAPI Driver。正向 WS 追加 `~websockets`，HTTP API 连接追加 `~httpx`。 |
| `HOST` | `127.0.0.1` | 原生部署监听地址；Compose 会覆盖为 `0.0.0.0`。 |
| `PORT` | `8080` | YawnBot HTTP、OneBot 反向 WS 和 WebUI 共用端口。 |
| `LOG_LEVEL` | `INFO` | NoneBot 日志级别。 |
| `SUPERUSERS` | `["123456789"]` | 超级用户，必须是 JSON 字符串数组。裸数字是 QQ 号（与原来的配置、NoneBot 自带的 `SUPERUSER` 权限一致）。也可以写 `qq:<QQ号>` 或 `telegram:<平台内 ID>`，按平台限定；裸数字不会把同号的 Telegram 用户当成超级用户。默认不必是群主/管理员也能用全部群管能力（见 [超级管理员全权](ai-agent.md#超级管理员全权)，`SUPERUSER_FULL_ACCESS` 控制）。 |
| `SESSION_EXPIRE_TIMEOUT` | `00:02:00` | NoneBot 多轮会话过期时间。 |

健康检查固定为 `GET /healthz`。它只表示 YawnBot FastAPI 进程可响应，不等价于 QQ 账号已经上线。

## OneBot V11

YawnBot 只依赖 OneBot V11 协议，不把 NapCat、Lagrange 等实现打进自己的镜像。

### 反向 WebSocket（推荐）

```dotenv
DRIVER=~fastapi
ONEBOT_V11_ACCESS_TOKEN=replace-with-a-random-onebot-token
```

OneBot 实现连接：

```text
ws://127.0.0.1:8080/onebot/v11/ws
```

Docker 部署时，如果 OneBot 实现在宿主机，连接宿主机公开的 `8080`；如果它在同一个 Docker network，可连接 `ws://yawnbot:8080/onebot/v11/ws`。两端 Token 必须一致。

### 正向 WebSocket

```dotenv
DRIVER=~fastapi+~websockets
ONEBOT_V11_WS_URLS=["ws://127.0.0.1:3001"]
```

### HTTP API

```dotenv
DRIVER=~fastapi+~httpx
ONEBOT_V11_API_ROOTS={"123456789":"http://127.0.0.1:5700"}
```

不要把 OneBot Token 与 WebUI 管理 Token 或 AI Key 复用。

## Telegram（可选）

默认不连接 Telegram，QQ 的反向 WebSocket 地址保持不变。需要同一实例处理
QQ 和 Telegram 时，在测试环境先完成数据库迁移演练，然后启用带 HTTP 客户端的驱动：

```dotenv
DRIVER=~fastapi+~httpx
TELEGRAM_BOT_TOKEN=
```

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | 留空 | 本机单 Bot 简写；在本机填入 BotFather Token，不要提交或分享。 |
| `TELEGRAM_BOT_MODE` | `polling` | 单 Bot 的连接方式。设为 `webhook` 还需要 FastAPI 驱动和预配置 HTTPS origin，保存后重启生效。 |
| `TELEGRAM_WEBHOOK_URL` | 留空 | Webhook 的部署端 HTTPS origin；页面不会显示或修改地址。 |
| `TELEGRAM_SELF_CHECK_GROUP_IDS` | 留空 | 可选，用英文逗号分隔最多五个负数群 ID。启动时仅检查 Bot 在指定群的管理员状态；留空不查询任何群。群 ID 不在 WebUI 回显。 |
| `TELEGRAM_GROUP_CAPTURE_TARGET` | 留空 | 可选，测试部署使用 `Bot数字ID:负数群ID` 明确授权原消息采集；旧单项格式继续有效。英文逗号可分隔最多五项，同一个群不能重复绑定。未配置或任一项格式无效时不采集。 |
| `TELEGRAM_GROUP_MEMORY_COMPACTION` | `0` | 仅部署端可设置；成员已获告知且同意模型整理时，设为 `1` 才会整理上面明确授权的群。此项不启用对话或主动发言。 |
| `TELEGRAM_BOTS` | `[]` | 兼容既有适配器配置；非空数组优先于单 Token，避免两处重复连接。 |

首次测试用单独的 Telegram Bot。不要在其他实例复用同一个 Token：适配器启用
启动新连接时会上游清除旧 webhook，切换模式前先确认没有另一实例使用同一 Token。两个平台的 Bot 自己的数字 ID 也应不同。
启动后发 `/yawn_ping` 验证 Telegram；QQ 仍通过原来的反向 WebSocket 收发。

`SUPERUSERS` 示例：`["qq:123456789","telegram:987654321"]`。裸数字只代表 QQ，
不会授权同号 Telegram 用户；平台前缀也不代表已为该账号开放尚未移植的功能。
WebUI 仅显示 Token 和含 Token 的 JSON 列表是否已配置，不回显内容。停用
Telegram 时清空单 Token 和兼容数组并重启即可，不需要更改 NapCat。
[WebUI 单 Bot 连接设置](webui.md#telegram-单-bot-连接设置)仅管理单 Token 与其连接方式，不改写兼容数组。

### Telegram 群消息采集（默认关闭）

先取得群管理员同意、告知成员和现有隐私退出方式，再为测试群配置上述采集目标。
目标群必须在 `TELEGRAM_SELF_CHECK_GROUP_IDS` 中，BotFather 隐私模式必须关闭，
且 Bot 必须是目标群管理员。逐群独立自检，两项都通过的群才会采集。
启动检查只证明启动时的权限；变更隐私模式后重启，收到机器人群成员权限变化时立即停止该 Bot 在该群的采集和对话，其他已授权群不受影响。重启才会重新验证。

数据库中必须已有同平台的 Bot、群和成员身份，且本群的群聊 Agent 总开关和
`group_agent` 群功能均须显式打开；不使用裸 ID 或 QQ 身份代替映射。
采集不要求 @，成员禁用群功能或选择隐私退出时不采集；只保留媒体元数据，
不下载文件，不复制转发或引用正文。消息沿用群的原始保留期，到期由每日任务清理。
不发送群聊回复，也不将 Telegram 群消息交给主动发言队列。默认不把群正文送给模型。
取得模型处理的许可后可另外启用整理，沿用 QQ 的批次阈值与失败重试，画像和摘要只留在本群。
没有可用模型时，失败状态可查看，不前移整理游标；对已验证成员的明确 @ 提及仍可形成关系记录。
撤消群的同意时关闭该群功能，从 `TELEGRAM_GROUP_CAPTURE_TARGET` 中移除对应项并重启。一个 Bot 绑定多个群时，私聊里没有点名群的群内代办不会自动选群。

## localstore / SQLite / ORM

```dotenv
LOCALSTORE_USE_CWD=true
SQLALCHEMY_ENGINE_OPTIONS={"connect_args":{"timeout":30}}
ALEMBIC_CONTEXT={"compare_server_default":true}
```

`LOCALSTORE_USE_CWD=true` 时运行时数据位于项目的 `data/`。Docker Compose 将 `/app/data` 持久化为 named volume。

仓库中的 `data/nonebot_plugin_orm/migrations/` 是源码，不是运行时垃圾。Docker 镜像会额外保存一份不可变 migration 副本，容器启动时同步到 mounted volume，再运行 `nb orm upgrade heads`，避免旧 volume 遮住新版本 migration。

原生部署升级仍建议手动执行：

```bash
uv run nb orm heads
uv run nb orm upgrade heads
uv run nb orm current
```

生产迁移、备份和回滚流程见 [部署与维护](../deployment.md)。

## Sentry（可选）

如果安装的 `nonebot-plugin-sentry` 需要错误上报，可配置：

```dotenv
SENTRY_DSN=
SENTRY_ENVIRONMENT=production
SENTRY_RELEASE=yawnbot@0.1.0
SENTRY_SAMPLE_RATE=1.0
SENTRY_DEBUG=false
```

留空 `SENTRY_DSN` 表示不启用上报。生产环境按隐私和流量要求调整采样率，排障结束后关闭 SDK debug 日志。


### Telegram 私聊开通

`YAWN_TELEGRAM_PRIVATE_REQUIRE_START=1` 才要求先向 Bot 发 `/start`，默认不改变既有行为。每个 Bot 单独记录开通状态。用户屏蔽后，解除屏蔽还要再发 `/start`。管理台「平台连接」可查看记录和撤销授权；被管理员撤销的用户不能用 `/start` 自行恢复。QQ 好友流程不变。部署前应先在经授权的数据库副本演练新增表及回滚。
