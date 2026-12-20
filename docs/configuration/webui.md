# WebUI 配置

YawnBot WebUI 与 NoneBot 共用同一个 FastAPI 进程，路径固定为 `/webui`。默认关闭。

```dotenv
WEBUI_ENABLED=false
WEBUI_ADMIN_TOKEN=
WEBUI_SESSION_TTL_HOURS=12
WEBUI_COOKIE_SECURE=false
WEBUI_USER_LOGIN_ENABLED=true
WEBUI_PUBLIC_URL=
WEBUI_REMEMBER_DAYS=30
WEBUI_LOGIN_ALERT=true
WEBUI_TRUSTED_PROXIES=
```

## 启用条件

1. `WEBUI_ENABLED=true`。
2. `WEBUI_ADMIN_TOKEN` 非空。长度不再强制，但公网访问建议 16 位以上的独立随机值；过短、字符单一或含常见弱口令片段时，启动日志和配置页「配置体检」会提示偏弱。
3. 原生部署需要先在 `webui/` 执行 `npm ci && npm run build`。
4. Docker 镜像在构建阶段自动执行前端构建，不需要宿主机安装 Node/npm。

启用条件不满足（Token 为空、前端产物缺失、WebUI 配置值写错）时，YawnBot 只跳过 WebUI 并在日志里写明原因，Bot 本体照常运行，不会再因为 WebUI 配置导致整个进程启动失败。`WEBUI_SESSION_TTL_HOURS` 越界会自动收敛到 1–168。

会话 Cookie 的签名密钥由服务器本地随机密钥（`data/webui/session.key`，首次启动自动生成）和运维 Token 共同派生：修改 Token 会让旧会话失效，而即使 Token 较短，拿到一份 Cookie 也无法离线穷举出 Token。

## 配置页

「环境配置」页按分类浏览（模型与提供商、运行与连接、管理后台与安全、Agent、游戏、番茄小说、自定义），支持跨分类搜索和“已自定义 / 未保存 / 有问题 / 外部覆盖 / 敏感项”筛选，状态写在 URL 的 `env.*` 参数里。顶部「配置体检」会列出当前文件里的非法值、偏弱的 Token、缺失的密钥等问题并可一键定位。

保存前前后端都会按配置目录推断的类型和范围校验（整数、小数、布尔、JSON、枚举、说明里写的取值范围），WebUI 启用时也不允许清空运维 Token。保存后需要重启生效；Docker 部署（镜像设置了 `YAWNBOT_SUPERVISED=1`）可直接在页面点「重启 YawnBot」，进程退出后由容器 `restart: unless-stopped` 拉起。

由镜像或 compose 固定的部署参数（`YAWNBOT_PINNED_ENV_KEYS` 列出的 `HOST`、`PORT` 等）在页面上标为「部署固定」，与真正的外部覆盖区分开。

## 平台接入和游戏安装

手工 Compose 部署将面板可管理的配置放在 `config/.env`，源码部署使用根目录 `.env`。在「平台连接 → 管理平台接入」选择平台。面板区分正在运行的配置和下次启动的配置。受进程环境覆盖的值请在部署处修改。

| `YAWN_PLATFORMS` | 启动行为 |
| --- | --- |
| `auto` | 默认注册两种适配器，保留无预配置的 QQ 反向连接监听。只有 Telegram 已配置时，先显示 Telegram。QQ 首次上线后两个平台都可见。 |
| `qq` | 只注册 OneBot V11。Telegram 设置及历史保留。 |
| `telegram` | 只注册 Telegram。保留 `~fastapi+~httpx` 驱动。隐藏 QQ 个人账号、QQ 专属工具和游戏。 |
| `both` | 注册两种适配器。离线时仍可检查两边的配置。 |

双平台下可按平台浏览概览、群聊、用户、好感度、授权、定时任务、番茄队列和审计。单平台下会直接使用接入的平台。自动模式首次接入 QQ 后，管理台收到实时概览就会更新导航。已有平台数据不会因切换被删除。

管理员可用 `Ctrl+K` 或顶部搜索同时查页面、群组和用户，手机点放大镜。群名、昵称和内部编号支持部分匹配，Telegram 平台 ID 支持完整匹配。群和用户分开展示，即使不同平台的账号同号，也可用平台标签核对。搜索结果仅返回名称、所属平台和内部编号。访客和个人账号在这个面板里只能搜索自己的页面。

按 ↑ ↓ 选择结果，光标在输入末尾时按 → 切换到同一行的成员权限、执行记录、定时任务或个人设置。按 Enter 打开。搜索按当前平台开始，双平台可随时切换。单平台部署打开未接入平台的旧群组或用户档案链接时，后台会提示先检查平台连接。

切换部署范围后，调度器只领取已接入平台的群任务，只为这些群恢复提醒。重新启用时按原有过期和补跑策略处理。双平台页面顶部的执行与失败数是当日全平台汇总，策略与限额由两个平台共用。Telegram 群任务需在原群内确认，面板允许暂停、恢复和取消。任务详情可跳到群组、创建者和执行轨迹。

管理端 `GET /webui/api/v1/deployment` 返回生效模式、待生效模式、游戏包状态和版本。保存配置需要当前版本。收到冲突提示时请先重新读取配置。

「游戏中心」按启动报告区分缺包、已停用、加载失败和运行中。手工 Compose 部署需保留根目录 `.env`，即便应用配置都在 `config/.env`。新部署建议只打包狼人杀。跑团已停止维护，停用且无待重启修改时，游戏中心不再显示该入口。可在项目根目录 `.env` 设置 `YAWN_GAME_PACKS=none`、`werewolf`、`rpg` 或 `all`，再执行 `docker compose up -d --build`。源码部署使用已存在的插件目录。`YAWN_GAME_WEREWOLF` 和 `YAWN_GAME_RPG` 分别决定启动时是否加载已安装的包。新模板默认关闭，旧配置未提供开关时保持启用。先结束对局再重启。停用不会删除历史战绩和模组。

狼人杀观战默认隐藏身份、夜间具体行动、出局原因和 AI 决策。运维人员打开「上帝视角」后才会收到这些信息，退出工作区会恢复隐藏。点座位可筛选时间线，真人座位可以进入成员档案。请勿在投屏时开启上帝视角。

调用管理接口时，先从 `GET /webui/api/v1/games/live?kind=werewolf` 读取 `eventLogId`。后续请求携带这个对局编号，避免在同一群开新局后误操作。

- `GET /webui/api/v1/games/werewolf/{groupId}/events?match={eventLogId}&after_seq={lastSeq}` 按服务端返回的 `lastSeq` 续读。首次请求用 0。切换 `reveal` 时也从 0 重新读取。
- `POST /webui/api/v1/games/werewolf/{groupId}/stop?match={eventLogId}` 需要运维写权限和 CSRF 令牌。对局消失返回 404，对局已替换返回 409。两种情况都应停止轮询并返回列表重新选择。

「运行概览」和「群 Agent」的消息曲线按北京时间分小时。在曲线上选取时间后可打开分群列表，继续查看这一小时内仍可见的消息。成员退出记忆或消息过期后，统计和明细都会排除相应记录。

「好感度」排行点昵称可进入「好感与签到 → 背包与称呼」。管理端只读取背包、好感和称呼，查看不会初始化个人任务。发放的道具和备注会进入道具记录。QQ 个人用户可在「玩法 → 背包」展开查看。概览的手动衰减只对筛选平台执行，策略配置和定时结算仍为全局。

## 平台连接状态接口

运维管理员可请求 `GET /webui/api/v1/platform-status`。未登录返回 401，访客和 QQ 个人账号返回 403。示例（QQ 已注册、暂未连上，Telegram 已连接）：

```json
{"data":{"platforms":[
  {"platform":"qq","enabled":true,"online":false,"bots":[],"lastError":null},
  {"platform":"telegram","enabled":true,"online":true,"bots":[{"account":"ExampleBot","mode":"polling"}],"lastError":null}
]},"meta":{}}
```

- 状态接口保留 QQ 和 Telegram 两行，其他已注册适配器仅展示名称与连接数量。面板按当前模式展示。`enabled` 表示**当前进程**已加载 QQ 适配器，或 Telegram 适配器已加载至少一条 Bot 配置，不代表刚保存的配置已生效。
- `online` 表示适配器当前登记了连接；这不是实时网络探测。`bots` 只含这些连接的 QQ 数字账号或 Telegram 用户名（不带 `@`，不可用时为空串）。QQ 能确认是 FastAPI 反向 WebSocket 时为 `reverse_ws`，否则为 `unknown`；Telegram 为 `polling` 或 `webhook`。
- Telegram 的 `lastError` 只显示此进程启动后最近观察到的一次连接失败类型：传输失败（`transport_error`）、凭据被拒（`credentials_rejected`）、轮询冲突（`polling_conflict`）或其他上游异常（`upstream_error`）。仅记录身份查询、设置/清除 Webhook 或拉取更新时的传输失败和可识别的异常响应；不记录普通消息发送错误。这是一条历史提示；连接恢复后仍可看到，重启后清空。QQ 的错误历史和未观察到的 Telegram 错误均为 `null`，不等于“从未出错”。接口不返回 Token、代理、URL、正文或原始异常。

## Telegram 单 Bot 连接设置

运维管理员在「平台连接 → Telegram 连接设置」可保存 Token、HTTP(S) 代理，或切换长轮询和 Webhook。Token 与代理留空会保留原值，不显示旧值。停用单 Bot、清除代理需单独确认。保存只写受管 `.env`，不会立即探测、重连、停用或重启；运行状态在重启前仍显示旧连接。没有可用的 WebUI 重启功能时，请在服务器手动重启。

- 单 Bot 默认长轮询，`DRIVER` 需包含 `+~httpx`。Webhook 还需要 FastAPI 驱动和部署端预先设置 `TELEGRAM_WEBHOOK_URL`：一个公网 DNS 域名的 HTTPS origin（只接受默认 443 或显式 :443，不含账号密码、额外路径、查询串或片段）。适配器会使用现有 `/telegram` 路由和 Telegram 请求密钥。页面只检查配置格式，不验证域名可达、证书或反代，也不会显示或修改地址。
- Webhook 只在预配置符合要求且有单 Bot Token 时才能启用。已有非空 `TELEGRAM_BOTS` 数组或外部模式、Token、代理覆盖时，这个表单不会改写它们；继续使用原部署配置。停用后新的进程不再注册该单 Bot 的回调；并不在保存过程中联络 Telegram 修改远端配置。

配置接口为 `GET /webui/api/v1/telegram-settings` 和 `PATCH /webui/api/v1/telegram-settings`。保存需要管理员会话、CSRF 和当前配置版本；遇到版本冲突请刷新并重新填写。响应不返回 Token、代理或 Webhook 地址；操作审计记录请求结果，不记录请求正文。请用项目自带的 `uv run nb run` 入口（官方容器也使用它）。该入口在 NoneBot 初始化前就保护默认输出，不打印完整配置、Telegram 适配器原始调试载荷或附带的异常，也过滤 HTTPX 里带 Bot Token 的请求摘要。正常连接提示仍可看到。Telegram 握手和轮询相关 Bot API 的异常只保留固定描述，不把远端响应或传输异常链传播到默认运行日志。自定义日志收集、包含栈局部变量的外部上报以及绕过项目入口不在此保护范围内。

平台页的 Telegram 启动自检只展示状态。隐私模式使用启动时已有的 Bot 信息；
只有部署端显式配置 `TELEGRAM_SELF_CHECK_GROUP_IDS` 才会查询指定群里的 Bot 管理员身份。
未提供隐私标志、群角色查询失败等情况标为未知，不视为通过。自检不会发送消息、
更改任何权限或读取群消息；需要重启才会重新执行。

## Cookie 与反向代理

`WEBUI_SESSION_TTL_HOURS` 范围为 1–168 小时。公网 HTTPS 部署必须设置：

```dotenv
WEBUI_COOKIE_SECURE=true
```

`false` 只适用于本机或受控内网 HTTP 调试。反向代理负责 TLS 终止时，仍应根据浏览器实际访问协议设置 Secure Cookie。

WebUI 登录 Token、OneBot access token 与 AI API Key 必须彼此独立。

WebUI 放在 Nginx/Caddy 等反向代理后面时，后端直接看到的来源 IP 是代理本身：登录限速会把所有人算成一个来源，设备列表和异地登录提醒也认不出地点。把代理的地址写进 `WEBUI_TRUSTED_PROXIES`（逗号分隔，支持网段，如 `127.0.0.1,172.18.0.0/16`），只有来自这些地址的请求才读取 `X-Forwarded-For` / `CF-Connecting-IP` / `X-Real-IP`；留空则一律不信任转发头，防止伪造。

前面还有 Cloudflare（橙色云）时，再加一个 `cloudflare`（展开为 Cloudflare 公布的全部回源 IP 段）。例如生产 Compose 里 Caddy 和 Bot 同在 `yawnbot-internal` 网络：

```dotenv
# 网段用 docker network inspect yawnbot-internal -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' 查
WEBUI_TRUSTED_PROXIES=172.18.0.0/16,cloudflare
```

`caddy reverse-proxy` 默认不信任上游，会把 `X-Forwarded-For` 写成它看到的 Cloudflare 节点；Bot 发现这一跳在 Cloudflare 段里，才改读 Cloudflare 加的 `CF-Connecting-IP`。绕过 Cloudflare 直连源站的请求上一跳不在可信段里，伪造这个头无效。只写 Caddy 网段、不写 `cloudflare` 时，记下的会是 Cloudflare 节点 IP，节点一变就会误报“新地点”。

## 登录状态与自动登录

登录页通过 `GET /webui/api/v1/auth/options` 读取可用入口。公开响应仅含入口开关和自动登录天数。管理员用运维 Token 登录。QQ 个人账号需要已启用 QQ 和个人登录。Telegram 入口需要启用 Telegram 私聊试点、网页登录和 HTTPS，使用独立的一次性码，详见 [Telegram 私聊试点](telegram-private-pilot.md#telegram我的空间登录)。

退出时服务端撤销当前会话。支持 BroadcastChannel 的浏览器会通知同源的其他标签页重新读取身份，通知不携带凭据。WebUI 使用 `X-Yawn-Session` 校验请求所属会话，旧页面与当前身份不符时服务端返回 409。

- 三种登录（运维、QQ 账号、访客）都有「自动登录」勾选框（默认勾选，浏览器会记住你的选择）。勾选时签发长效 Cookie，`WEBUI_REMEMBER_DAYS` 天（1–365，默认 30）内再打开 WebUI 免登录；不勾选时是浏览器会话 Cookie，最长 `WEBUI_SESSION_TTL_HOURS` 小时，关掉浏览器就要重新登录。公共电脑上不要勾选。
- 会话剩余有效期不到一半时，`GET /auth/session` 会用同一个会话编号和 CSRF 续签；前端打开页面、每 10 分钟、以及切回标签页时都会调用它，所以正在使用的页面和常用的浏览器不会中途掉线。
- 登录失效时登录页会提示“登录已过期”，QQ 账号登录会记住上次填的 QQ 号。

## 访客访问

访客访问策略、访问码轮换和群级 allowlist 由管理员登录 WebUI 后配置，不需要把访客明文凭据写进 `.env`。后端使用角色与群级 scope 校验；访客只有被授权群的只读数据投影，不获得环境配置、审计、调试、写 API 或管理员 WebSocket。

在「访客访问」生成访问码，选择允许查看的群，再开启总开关。可以按平台及开放状态筛选，或者从「群组 → 群详情 → 访客授权」直达某一个群。复制授权行的访客链接后，单独交付访问码。访客登录成功后会直接进入目标群。关闭总开关或轮换访问码会让原有访客会话失效。

## 消息与成员

在「运行概览 → 消息走势」滑动曲线或使用左右方向键定位整点，点「查看分群」进入群消息。在群 Agent 驾驶舱里可以选择 6 小时、24 小时、3 天或 7 天，点高峰后直接查看消息。图表和小时筛选按北京时间，消息、排行与分群都仅纳入保留期内且成员未退出记忆的记录。概览按 15 秒缓存统计，明细实时读取。

## QQ 个人账号

普通 QQ 用户可以开一个只属于自己的网页账号，用「QQ 号 + 自己设的密码」登录（登录页的「QQ 账号」标签）。运维 Token 登录与访客访问码保持不变。

- **开通 / 重设密码**：私聊 Bot 发 `/网页密码`（不带参数）拿一次性设置码（8 位，10 分钟有效，只能用一次，最多试 5 次），再到登录页「用设置码设密码」。也可以直接私聊发 `/网页密码 新密码`，Bot 会尽量撤回这条消息、提示你自己撤回，并且这条消息不会写进日志；在群里发会被拒绝。也可以跟私聊 Agent 说“帮我弄个网页登录的设置码”，设置码由 Bot 直接私发，不经过模型，Agent 也不接受密码。
- **让私聊 Agent 带着开通（新人引导）**：跟 Agent 说“我想登录网页”“帮我设个网页密码”，Agent 用 `webui_account` 工具：`guide` 告诉你进行到哪一步、登录网址（`WEBUI_PUBLIC_URL` + `/?login=qq`）和账号怎么填；`ask_password` 让 Bot 直接私发提示，你**下一条私聊**就是你自己定的密码，由系统直接收走、按同样的规则校验、scrypt 加密保存（5 分钟内有效，不合格可重发，连错 3 次或发「取消」结束，发命令也会结束）。这条消息不写日志、不进对话历史、不给模型看，Agent 只知道“设好了没有”；设好后 Bot 直接把登录网址发给你，并记进聊天记录方便 Agent 接着引导。
- **管理**：`/网页登录` 查看账号状态、在线设备数和可管理的群；`/网页登录 设备` 查看在线设备与最近登录记录；`/网页登录 提醒 新地点|每次|关闭` 设置登录提醒；`/网页登录 下线` 让所有设备退出；`/网页登录 注销` 删除账号。设密码、改密码都会让旧登录全部失效。也可以直接问私聊 Agent“我的网页现在登录着几台设备”，Agent 用 `webui_account` 的 `sessions` 动作只读查看（只给设备描述和 IP 段）。
- **登录设备**：每次 QQ 账号登录都登记为一台设备（按 User-Agent 认出系统和浏览器、IP 段、登录时间、最近活跃、是否自动登录），网页「账号与数据」里可以看到全部在线设备，单独下线某一台、或“下线其他设备”（不改密码）；每个账号最多同时 20 台，超出时最久没用的那台自动下线。功能上线前就登录着的会话第一次访问时自动补登记，不会被踢下线。
- **异地登录提醒**：登录的 IP 段（IPv4 /24、IPv6 /48）不在以前的登录记录和在线设备里时记为“新地点”，Bot 私聊提醒本人（时间、设备、IP 段和处理办法），并在登录记录里标出；本人可以改成每次登录都提醒或关闭，`WEBUI_LOGIN_ALERT=false` 全站不发。第一次登录不提醒。提醒内容会记进私聊历史，私聊 Agent 下一轮能接着回答“这是怎么回事”。
- **数据**：设备与登录记录存在 `data/webui/user_devices.json`（权限 0600，只存会话编号的哈希，拿到文件也冒充不了会话；最近 20 次登录），**不需要迁移**；注销账号时一起删除。
- **能看到什么**：
  - 「我管理的群」：只列出你是群主/管理员的群，打开时再向 QQ 实时确认一次身份（Bot 离线时可以只读查看，开关群功能要等 Bot 上线）。每个群有「群关系洞悉」（只读、按访客口径精简，不显示证据与来源）和「群功能设置」（与群里 `/面板` 写同一份设置）。
  - 「私聊人设」：调整 Bot 和你一对一私聊时的人设，受「私聊 Agent → 人设」策略约束（是否允许自己改、每日次数、可改字段）。
  - 「账号与数据」：改密码、登录设备（单独下线 / 下线其他设备 / 退出所有设备）、最近登录记录、登录提醒设置。
- **安全**：密码用 scrypt 加盐哈希，存放在 `data/webui/user_accounts.json`（权限 0600），不进数据库，因此**不需要迁移**；登录按 IP（5 分钟 20 次）和按账号（15 分钟 8 次）双重限速，账号不存在与密码错误返回同一句话。所有 `/me/*` 接口在服务端按会话里的 QQ 号与群角色校验，只能读写自己的数据。

```dotenv
# 关闭后隐藏 QQ 账号入口并拒绝个人登录。运维和访客登录不受影响。
WEBUI_USER_LOGIN_ENABLED=true
# 对外访问地址，Bot 私聊里给出的登录链接用它（会带 ?login=qq 直接打开 QQ 账号登录）
WEBUI_PUBLIC_URL=https://bot.example.com/webui
```

## 地址

- 管理台：`http://HOST:PORT/webui`
- API：`/webui/api/v1`
- YawnBot liveness：`/healthz`

生产反向代理、备份、迁移与安全要求见 [部署与维护](../deployment.md)。
