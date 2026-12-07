# 生产部署、升级与回滚

本文只处理生产运维：Docker/原生运行边界、SQLite 备份、ORM migration、升级、回滚、反向代理与安全。第一次运行请先看根目录 [README](../README.md)，配置项看 [`docs/configuration/`](configuration/README.md)。

## 1. 当前运行边界

YawnBot 当前仍按**单实例**设计：

- SQLite 保存平台数据、Agent 数据、提醒、任务和局末记录；
- RPG/狼人杀局内状态仍主要驻留单进程内存；
- 不支持多个 YawnBot 实例同时消费同一群的游戏动作；
- 不保证进程重启后恢复未结束的游戏；
- `data/` 必须持久化并纳入备份。

仅把 SQLite 换成远程数据库不能解决双引擎问题。多实例前必须先完成房间所有权、租约/fencing token、跨实例动作路由和幂等恢复。

## 2. Docker Compose 生产基线

仓库根目录的 `compose.yaml` 用于本地构建和 clean-deploy smoke。生产环境使用
`deploy/production/compose.yaml`，只接受 GHCR 的不可变 digest 引用：

```bash
ghcr.io/wohaokunr/yawn_bot@sha256:<release-digest>
```

服务器固定目录为：

```text
/opt/yawnbot/config/.env           运行时配置与密钥（WebUI 环境配置页读写的就是它），权限 660，目录 2770
/opt/yawnbot/.env                  指向 config/.env 的符号链接
/opt/yawnbot/compose.yaml          生产 Compose
/opt/yawnbot/bin/deploy-release    部署入口
/opt/yawnbot/data/                 持久数据
/opt/yawnbot/data/backups/         部署前 SQLite online backup
/opt/yawnbot/deployments/          每次成功部署的 manifest
```

生产 Compose：

- 只运行一个 `yawnbot` 服务；
- 把 `/opt/yawnbot/data` 挂载到 `/app/data`，`/opt/yawnbot/config` 挂载到 `/app/config`；
- 应用配置不走 `env_file`：入口脚本每次进程启动都从 `YAWNBOT_ENV_FILE=/app/config/.env`
  重新加载，WebUI 保存后重启容器即生效；compose `environment` 与 `onebot.env`
  里的键仍优先，并在面板上显示为外部覆盖；
- 容器经 `group_add` 加入 `config/` 的属组（部署用户组），以便读写配置文件；
- 只把 `8080` 绑定到宿主机回环地址；
- 使用 `/healthz` 做 liveness；
- 容器以非 root 用户运行；
- 连接共享的 `yawnbot-internal` 网络；
- 禁止容器启动时自行迁移，migration 只由部署脚本显式执行。

可在 `.env` 增加：

```dotenv
YAWNBOT_AUTO_MIGRATE=false
```

`.env` 不由 GitHub Actions 下发。OneBot Token、AI API key、WebUI token 等密钥只在
服务器长期保存。

## 3. 为什么容器启动前要同步 migration

仓库的 canonical migration 位于：

```text
data/nonebot_plugin_orm/migrations/
```

但 Compose 又把整个 `/app/data` 挂成持久 volume。如果直接依赖镜像中的 `/app/data`，第一次创建 volume 后，后续新镜像里的 migration 会被旧 volume 内容遮住。

因此 Dockerfile 把版本化 migration 额外复制到：

```text
/opt/yawnbot/migrations
```

`deploy/docker-entrypoint.sh` 每次启动先同步到：

```text
/app/data/nonebot_plugin_orm/migrations
```

再执行 ORM upgrade。不要把这个同步步骤删掉，也不要把运行时数据库反向复制回仓库 migration 目录。

## 4. SQLite 备份

### 4.1 生产部署：SQLite online backup

`deploy-release` 在停止旧容器前通过 Python `sqlite3.Connection.backup()` 创建一致性
快照，并执行 `PRAGMA integrity_check`。文件名为：

```text
/opt/yawnbot/data/backups/pre-deploy-<version>-<UTC timestamp>.sqlite3
```

默认保留最近 10 份。不要把在线 WAL 数据库直接用 `cp` 复制成备份。

### 4.2 手工维护：停机冷备份

升级前先停止 YawnBot，确保没有继续写 SQLite：

```bash
docker compose stop yawnbot
```

然后备份整个 data volume，而不是只备份一个 `db.sqlite3`。这样可以同时保留数据库、WAL/SHM、Agent 媒体索引和其他需要恢复的运行时数据。

具体 volume 名可查看：

```bash
docker compose config --volumes
```

或：

```bash
docker volume ls
```

把 volume 内容复制/打包到独立备份目录后，再继续升级。备份必须存放在 volume 之外，否则删除 volume 时会一起丢失。

### 4.3 原生部署

停止 Bot 后备份整个 `data/`，至少包括 SQLite 主文件以及同目录可能存在的：

```text
*.sqlite3
*-wal
*-shm
```

不要在进程仍写入 WAL 时只复制主数据库文件。需要在线备份时使用 SQLite 官方 backup API/命令，而不是普通文件复制。

## 5. ORM migration

仓库可能存在多个 migration head，因此统一使用 `heads`：

```bash
uv run nb orm heads
uv run nb orm current
uv run nb orm upgrade heads
uv run nb orm current
```

Docker 自动迁移执行的也是：

```text
nb orm upgrade heads
```

模型发生变化后生成 migration：

```bash
uv run nb orm revision -m "short description"
```

自动生成脚本必须人工审查，尤其是 SQLite table rebuild、外键、nullable/default 变化。migration 属于源码，必须与触发它的模型变更一起提交。

群任务领取凭证迁移 `a61d902ecf37` 只新增一张表。有领取记录时会拒绝直接降级，
以免抹去凭证但保留已发积分，导致日后重复领取。请按备份恢复流程回退。

礼物凭证迁移 `b591de306f24` 也只新增表和索引。已有送礼处理记录时禁止直接降级；
请还原升级前的一致性备份。

### Telegram M0：身份迁移副本演练

2026-12-06 经仓库所有者确认，[#134](https://github.com/Wohaokunr/yawn_bot/issues/134)
已用[合成旧库](../tests/test_identity_migration.py)完成升级、回退和再升级验收，未演练真实生产库，也未部署。
此例外仅适用于 #134；后续涉及数据库结构的迁移仍须先在隔离的生产库副本中演练，见[路线图 #152](https://github.com/Wohaokunr/yawn_bot/issues/152)。

需要复核 M0 时，可选择按下面的步骤使用 M0 升级前的生产库副本。

1. 由维护者准备升到 M0 **之前**的 SQLite 一致性备份，以及同一备份点的
   `data/affinity/users/`；保留原备份不动。不要在写入 WAL 时直接复制主库文件。
   若只有已经过 M0 或已有非 QQ 数据的库，不要在该库上强行回退；请找迁移前的备份。
2. 在隔离环境另建一份可丢弃的检出和工作副本。用 [#155](https://github.com/Wohaokunr/yawn_bot/pull/155)
   合并时的代码及对应依赖，不用后续功能的迁移链代替 M0 本身。提前准备依赖；
   演练时不启动 Bot，不加载生产 `.env`，不挂载生产卷，不连接 QQ 或 Telegram。
   确认下面两个路径都指向可丢弃的工作副本，不是原备份或指向生产的符号链接。
3. 在该检出的仓库根目录运行。先看 `current`，核对它与备份点的迁移版本相符；
   不相符就停下来查明来源，不要用 `stamp` 跳过迁移。

```bash
export ENVIRONMENT=prod LOCALSTORE_USE_CWD=true
export SQLALCHEMY_DATABASE_URL='sqlite+aiosqlite:////绝对路径/演练工作副本/yawnbot.sqlite3'
export AFFINITY_DATA_DIR='/绝对路径/演练工作副本/affinity'
uv run --python 3.10 nb orm current
```

确认备份版本无误后，分阶段执行并核对：

| 阶段 | 命令 | 核对 |
| --- | --- | --- |
| 基线 | 不写库；记录迁移版本、完整性检查、已有外键异常和关键表行数 | 保存 QQ 用户、群、成员、签到、权限、提醒等的基线；保留好感文件的本地校验值 |
| 升级 | `uv run --python 3.10 nb orm upgrade heads` | `current` 含 `c4a1d3e5b7f9`；旧 QQ 主键不变，`platform=qq` 且 `platform_id` 等于原 ID 文本；好感文件位于 `users/qq/` |
| 回退 | `uv run --python 3.10 nb orm downgrade f6b8d0a2c4e6` | 旧版表结构和好感文件路径恢复；用旧版代码对副本做不联网的 QQ 历史数据读取，核对外键和行数不劣于基线 |
| 再升级 | 恢复演练检出中的原始迁移目录后，再运行 `upgrade heads` 和 `nb orm check` | 再次核对版本、外键、行数和文件内容；无待生成迁移 |

每一步不通过就停止并保留诊断。回退命令可能改写当前检出的迁移目录，不要把这些改动提交。
验收时只记录备份对应版本、代码 SHA、检查是否通过和必要的匿名统计，不要把 SQLite、好感文件、
QQ 号、消息正文或生产配置附到 GitHub。生产回滚仍按下文的备份恢复流程执行。

#### 分阶段核对 SQLite 副本

可从当前代码取 [离线检查脚本](../tools/check_m0_rehearsal.py)，直接用 Python 3.10
运行；执行迁移本身仍使用上面的固定版本。以下文件必须是演练过程中分别
保存的、独立且无人写入的一致性快照，不是在线库；不要删除 WAL 等旁文件来通过检查。

```bash
python tools/check_m0_rehearsal.py upgraded before.db after-upgrade.db
python tools/check_m0_rehearsal.py downgraded before.db after-downgrade.db
python tools/check_m0_rehearsal.py reupgraded before.db after-reupgrade.db
```

检查只读，不打印文件路径、原始 ID 或内容。检查项包括 M0 修订与平台列、SQLite 完整性、
零外键异常、升级后 QQ 映射，以及用户、群、成员、签到、权限、提醒
共八张关键表的行数与主键集合（包括联合主键）。若基线本已有外键异常，脚本会停止，需本地人工比对，不能当作通过。
如还要核对同一备份点的好感文件，加 `--affinity` 并传入两份相互独立的
`affinity/users/` 目录（不要传 `qq/` 子目录）。升级和再升级检查 `users/qq/`，
回退检查 `users/`。脚本逐文件核对内容和正确位置，不输出文件名、QQ 号或校验值。

```bash
python tools/check_m0_rehearsal.py upgraded before.db after-upgrade.db \
  --affinity before-affinity/users after-upgrade-affinity/users
```

退出码 0 只表示所给快照通过所选检查；脚本不认证备份来源，也不校验历史记录正文
或旧版程序读取行为，不能代替完整的生产副本演练。

## 6. 标准升级流程

### Docker / GitHub Release

1. Release workflow 重跑 quality gates，并发布带 SBOM/provenance 的 GHCR 镜像。
2. `deploy-production` 把 `image@sha256:digest`、版本和 commit SHA 传给服务器。
3. 服务器在旧实例仍运行时做 SQLite online backup 并校验。
4. 拉取不可变镜像。
5. 停止旧 YawnBot；NapCat 不参与此生命周期。
6. 使用新镜像显式执行 `nb orm upgrade heads`。
7. 执行 `docker compose up -d --no-deps yawnbot`。
8. 等待 `/healthz`，然后记录 deployment manifest。
9. 确认 OneBot V11 重连，再验证 WebUI/关键命令。

每份 manifest 记录 previous/current image、commit SHA、DB backup、迁移前后状态、
目标 migration heads 和部署时间。

### 增量构建/拉取原则

- Release BuildKit cache 持久化到 GHCR `:buildcache`，clean GitHub runner 优先复用
  未变化的构建层，而不是每次从公网重新安装全部依赖。
- WebUI 的 npm cache 由 `actions/setup-node` 按 `webui/package-lock.json` 复用。
- Playwright Chromium 位于独立 `browser-runtime`；只有
  `deploy/docker/playwright-version.txt`（必须与 `uv.lock` 中 Playwright 版本一致）
  变化时才重新安装浏览器和对应系统依赖。
- 生产机拉取不可变 YawnBot digest 时 Docker 自动复用已有 layer；目标 digest 已经
  在本机时 `deploy-release` 完全跳过 registry pull。
- NapCat/NTQQ 使用独立且版本固定的 Compose，只在首次 bootstrap 或显式修改
  `NAPCAT_IMAGE` 时拉取/升级，不参与 YawnBot Release。

生产 bootstrap 会建立 `/opt/yawnbot/onebot.env` 作为 OneBot token 的单一来源，
并调用 NapCat bootstrap 生成 `ws://yawnbot:8080/onebot/v11/ws` 的 Reverse WebSocket
模板。已有 NapCat 容器会优先复用其 QQ/config/plugins bind mount，避免重新登录。

Release 在部署镜像前还会把一个只包含 `compose.yaml`、`deploy-release`、
`deploy-ssh-command`、`sync-control-plane` 的小型控制面 tar 包通过受限 SSH stdin
同步到服务器。服务器先校验 SHA-256、文件白名单、Shell/Compose 语法，再原子替换，
因此以后部署脚本升级不需要人工登录服务器。已经运行旧版 forced-command 的服务器
需要 **一次性重新执行最新 `bootstrap-production-opencloudos9.sh`** 来安装同步入口；
完成这次迁移后，后续 Release 全自动维护控制面。

### 原生 Windows/Linux

1. 停 Bot、备份 `data/`。
2. `git pull --ff-only`。
3. `uv sync --locked`。
4. `uv run nb orm upgrade heads`。
5. 启用 WebUI 时重新 `npm ci && npm run build`。
6. Playwright 版本变化或浏览器缺失时执行 `uv run playwright install chromium`。
7. `uv run nb run`。
8. 检查启动报告、`/healthz` 和 OneBot 连接。


### 可选：启用 Telegram 文本联通测试

请先在隔离的测试部署完成数据库迁移演练，再启用 Telegram。本阶段使用轮询，
不会新增公开 webhook，也不改变原来的 OneBot 反向 WebSocket 地址。
编辑本机的 `.env`：

```dotenv
DRIVER=~fastapi+~httpx
TELEGRAM_BOT_TOKEN=
```

在本机填入测试 Bot 的 Token，不要提交或发到聊天。既有的非空 `TELEGRAM_BOTS`
配置仍然优先；详见 [Telegram 配置参考](configuration/core.md#telegram可选)。
若该 Bot 已被其他服务使用，
不要把同一个 Token 给第二个实例：上游轮询会撤销现有 webhook。两个平台
的机器人本身也应使用不同的数字 ID（NoneBot 的在线 Bot 注册表按 ID 索引）。
单 Token 留空、兼容数组为空时仍是原来的 QQ 单平台部署。
启动后私聊发送 `/yawn_ping` 应收到「YawnBot 在线」；发送
`/yawn_ping 测试文本` 应收到原样文本。用 `/help` 查分类，发 `/help 1`
或 `/help 分类名` 查看详情；`/操作`（也可用 `/actions`）只列出当前账号在
Telegram 私聊里可用的命令。帮助和操作只发纯文本，不等待下一条普通消息。
私聊不会启动完整 Agent。普通群和超级群支持以下纯文本命令：

- `/help`（或 `/help 1`）与 `/操作` 按当前成员权限展示命令。
- `/签到`、`/签到状态` 和 `/面板` 只操作或显示发命令者在当前群的数据。
- `/群管理` 显示本群开关；例如 `/群管理 关闭 签到`、`/群管理 开启 个人信息`。
  只可修改当前群的「签到」和「个人信息」，不会更改 QQ 或其他群的设置。
  已存在的用户级覆盖仍按原权限优先级生效。Bot 的隐私模式下可以把
  命令头写成 `/签到@机器人用户名` 等形式。
- `/好感`、`/好感榜` 和 `/好感权益` 提供当前群的好感查询、榜单和等级说明。
- `/好感任务`（或 `/每日任务`）查看今日进度；当天在本群签到后，
  发 `/好感任务 领取` 可领 2 本群签到积分。`/周任务` 从北京时间周一开始计数，
  本周在本群累计签到 3 天后，发 `/周任务 领取` 可领 5 本群签到积分。
  查看不会自动领取，同群同项每期只发一次；不发个人好感，不显示其他群的进度。
- `/送礼 礼物 [数量]` 只扣本群积分、增加本群好感；次数、等级折扣和每日好感上限按本群计算。
  同一条消息不会重复扣分，群内送礼不触发个人任务、来信或回礼。
- `/好感商店` 显示公共目录与基础价；`/兑换 道具 [数量]` 只扣当前群的签到积分，
  道具进入发命令者自己的 Telegram 背包。个人折扣、库存请私聊查看。
- 群内的 `/背包`、`/使用道具`、`/来信` 只提示手动转到 Bot 私聊；不会公开
  个人内容、执行操作或代发私信。关闭本群签到时，这些提示同样受群开关限制。
- 已核实身份的群管可用 `/定时提醒 创建 早读 | 每天 07:00 | 开始早读`，
  用 `/定时提醒 列表` 查询，或用 `查看`、`停用`、`启用`、`确认删除` 加编号管理。
  提醒使用北京时间，到点由创建它的 Bot 发回原群；支持纯文本和普通 `@用户名`，
  不支持 `@全体成员`。每人在同一群最多可创建 70 条。

另有两条诊断命令：

- 群里发 `/yawn_group_ping@机器人用户名 测试文本` 检查群回复；没有参数时回在线状态。
- 群里发 `/yawn_admin_ping@机器人用户名` 检查群管鉴权。Telegram 的群创建者和
  管理员分别映射为群主和管理员；无法核实角色时不授予群管权限。
  [Telegram 的 getChatMember 文档](https://core.telegram.org/bots/api#getchatmember)说明，
  要稳定查询其他成员的角色，Bot 需是群管理员。

群聊不启用 Agent 对话或主动插话；媒体、匿名发言、频道和论坛话题暂不处理。
成员关系根据收到的群消息登记，本阶段不做完整的入退群同步。


## 7. 回滚

代码回滚不等于数据库回滚。

发布前至少记录：

- Git commit；
- ORM migration heads；
- data/SQLite 备份；
- Docker 镜像/tag（如使用）；
- 关键 `.env` 配置版本（不要把密钥写进版本库）。

如果新版本只改代码、没有 migration，可停止新版本后切回旧 digest 再启动。

如果已执行 schema migration：

1. 先阅读对应 downgrade 是否真实可逆；
2. 在数据库副本验证 downgrade；
3. 无法确认安全时，不要强行 downgrade；
4. 恢复发布前的完整 data/SQLite 备份，再切回对应代码版本。

部署脚本在 migration 或 healthcheck 失败时会退出并保留诊断现场，不会自动 downgrade
schema、恢复旧数据库或偷偷切回旧镜像。

## 8. GitHub production Environment

`production` Environment 只保存连接服务器所需的四项：

```text
DEPLOY_HOST
DEPLOY_USER
DEPLOY_SSH_PRIVATE_KEY
DEPLOY_HOST_KEY
```

运行时业务密钥不进入 GitHub Actions。建议为 production Environment 开启 required
reviewers；同一时间只允许一个 production deploy。

## 9. 反向代理与 HTTPS

公开 WebUI 时，推荐让 Caddy/Nginx/Traefik 等在 YawnBot 前终止 TLS：

```text
Internet
   │ HTTPS
   ▼
Reverse Proxy
   │ HTTP / WebSocket
   ▼
YawnBot :8080
```

代理需要正确转发：

- `Host`；
- WebSocket `Upgrade` / `Connection`；
- 原始客户端地址相关 header（按你的代理策略）；
- `/webui`、`/webui/api/v1` 以及 OneBot WS 所需路径。

启用公网 WebUI 时：

```dotenv
WEBUI_ENABLED=true
WEBUI_ADMIN_TOKEN=<建议16位以上的随机值>
WEBUI_COOKIE_SECURE=true
```

### 生产内置 Caddy 反代

生产 Compose 自带 Caddy（`public-https` profile），域名写在
`deploy/production/compose.yaml` 的 `YAWNBOT_PUBLIC_DOMAIN`，随控制面由 GitHub
Actions 下发，`deploy-release` 在健康检查通过后启动它。要公开 WebUI：

1. 把域名 A 记录解析到服务器公网 IP（Cloudflare 先用灰云 DNS only，证书签发后若开橙云，
   SSL/TLS 模式设为 Full (strict)）；
2. `deploy-release` 会在服务器本地补齐 `/opt/yawnbot/config/.env` 里缺失的 WebUI 三项：
   `WEBUI_ENABLED=true`、`WEBUI_COOKIE_SECURE=true`，以及用 `secrets.token_hex(32)`
   生成的 `WEBUI_ADMIN_TOKEN`。已有的键不会被覆盖，改动前备份为 `.env.bak-<时间>`，
   token 只写入服务器文件，不打印、不经过 GitHub。登录 WebUI 时到服务器上查看该值。
   已有 Token 较短时只打印提示、不中断部署；登录后可在「环境配置 → 管理后台与安全」
   里换成新 Token，再点页面上的「重启 YawnBot」生效；
3. 腾讯云安全组入站放行 TCP 80、TCP 443（以及 UDP 443 供 HTTP/3），服务器
   firewalld 如启用也要放行；8080 不要放行；
4. 发版部署。证书自动签发并存放在 `/opt/yawnbot/caddy/`。

在服务器 `touch /opt/yawnbot/public-https.disabled` 后再部署即可停掉公网入口。

旧布局的 `/opt/yawnbot/.env` 由 `deploy-release` 首次运行时自动迁入 `config/.env`，
原文件留作 `.env.pre-config-<时间>`，原位置换成符号链接。迁移后若要回滚到不含
`yawnbot-load-env` 的旧镜像（v0.1.7 及更早），需同时换回旧版 compose，否则旧镜像读不到配置。

不要直接把管理 Token 写进镜像。优先用 Compose secrets、宿主机环境、受限权限的 `.env` 或其他密钥管理方式注入。

## 10. 网络与端口

反向 WebSocket 模式下，OneBot 实现需要访问：

```text
/onebot/v11/ws
```

WebUI 使用：

```text
/webui
/webui/api/v1
```

健康检查使用：

```text
/healthz
```

如果 WebUI 不需要公网访问，可以只让反向代理/内网访问 8080，不要直接暴露管理端。

## 11. 安全基线

- OneBot access token、WebUI admin token、AI API key 三者分离；
- `.env`、数据库、浏览器 profile、缓存和备份不提交 Git；
- WebUI 公网访问使用 HTTPS + Secure Cookie；
- 生产运行保持单 YawnBot 实例；
- 只给容器/服务用户必要文件权限；
- 定期检查 data volume 磁盘空间和备份可恢复性；
- Agent 外部媒体/文件域名使用 allowlist；
- 不把个人浏览器 profile 给番茄 Playwright 使用；
- 不在生产长期打开 `AGENT_DEBUG_LOG=true`。

## 12. 发布前质量门槛

```bash
python tools/repo_guard.py
uv run pytest -q
uv run ruff check src tests tools
uv run pyright src tools
uv run python -m compileall -q src tools
git diff --check

cd webui
npm ci
npm test -- --run
npm run typecheck
npm run build
```

插件发现冒烟：

```bash
uv run python -c "import nonebot; nonebot.init(); nonebot.load_from_toml('pyproject.toml'); required=('yawn_core','yawn_core:yawn_agent','yawn_core:yawn_rpg','yawn_core:yawn_werewolf','yawn_core:yawn_fanqie'); missing=[name for name in required if nonebot.get_plugin(name) is None]; assert not missing, missing"
```

容器发布还应检查：

```bash
docker compose config
docker compose build
docker compose up -d
docker compose ps
```

发布前必须在 CI 或目标主机执行一次完整 image build 与 `/healthz` 启动 smoke；仅做 Compose YAML 静态解析不足以证明 clean deploy 可用。

### 可选：本地验证 Telegram 媒体编码

```bash
docker compose build yawnbot
docker build --file deploy/docker/telegram-media.Dockerfile --tag yawnbot:telegram-media-smoke .
```

该衍生镜像仅用于本地或 CI 验证。构建以 Bot 运行用户在无网络的构建步骤里
使用合成素材验证 Opus 音频和两帧无声 H.264；缺少编码器会令构建失败。
默认 Compose、沙箱及发布镜像不变，构建通过不代表线上已经启用。
