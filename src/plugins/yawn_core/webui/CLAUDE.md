# webui（后端）— 管理台 API

FastAPI 应用，挂在 NoneBot 驱动上，前缀 `/webui/api/v1`（`config.API_PATH`），并从仓库根
`webui/dist` 托管前端单页应用。前端源码与约定见 [仓库根 webui/CLAUDE.md](../../../../webui/CLAUDE.md)。

## 启用与认证

- `WEBUI_ENABLED=true` 时 `config.validate_enabled_config()` 检查 Token 非空、`webui/dist/index.html` 存在；不满足只记错误日志并**跳过挂载 WebUI，绝不让 Bot 启动失败**。Token 长度不强制，偏弱只告警（`environment_schema.admin_token_warnings`）。会话签名密钥 = `data/webui/session.key` 本地随机密钥 + Token（`auth._secret`）。
- `auth.py`：单运维 Token 登录 → 签名会话 Cookie（`yawn_webui_session`）+ CSRF + 登录限速。会话角色分 `admin` / `guest` / `user`（QQ 个人账号，会话带 `uid` 与 `cv` 凭据版本，改密码/下线即失效；账号存储与哈希在 `../webui_accounts.py`，私聊命令在 `../webui_account_commands.py`）。`POST /auth/user`、`/auth/user/setup` 按 IP 与账号双重限速。
- 自动登录：三种登录都收 `remember`，会话带 `rem`；勾了给 `WEBUI_REMEMBER_DAYS` 天的长效 Cookie，否则是浏览器会话 Cookie（`auth.set_session_cookie`，所有发 Cookie 的地方都走它）。`GET /auth/session` 在剩余有效期不到一半时用**同一个 sid 和 CSRF** 续签（`auth.renew`），前端每 10 分钟和切回标签页时调一次。
- 登录设备（只有 `user` 角色）：`../webui_devices.py` 按 sid 哈希登记设备（UA 描述、IP 段、最近活跃、是否自动登录）与最近 20 次登录，JSON 无迁移。`deps.user_session_is_current` 在版本号之后再查设备名单：被单独下线的（墓碑）401，名单里没有也没墓碑的老会话自动补登记。凭据版本加一时（改密码/退出所有设备/停用）`webui_accounts` 会清空在线名单。新登录的 IP 段不在旧记录里算“新地点”，`auth_routes._schedule_login_alert` 按本人偏好与 `WEBUI_LOGIN_ALERT` 后台私聊提醒（`webui_account_commands.send_login_alert`）。真实 IP 用 `auth.client_ip`：只有直连方在 `WEBUI_TRUSTED_PROXIES` 里才看转发头，限速也用它。
- `deps.py`：路由共享依赖与响应信封；访客只能看 allowlist 内的群（`guest_access.py`）。**任何新只读接口都要想清楚访客能不能看、返回字段是否需要裁剪、opt-out 成员是否被过滤。**
- `user` 角色只能访问 `/me/*`（`self_service_routes.py`）和挂了 `RelationViewSession` 的关系只读接口（自己是群主/管理员的群，`user_scope.ensure_group_manager`：DB 角色候选 + `user_can_manage_group` 实时确认，Bot 离线时只读放行、写 503）。另外 `/agent/groups/{id}/config`、`/agent/groups/{id}/persona*`（`GroupAgentRead/WriteSession`：admin 任意群，user 只限自己管理的群、写要实时确认，`GROUP_MANAGE_WEBUI=false` 时 403）和 `GET /agent/persona-library`（`AdminOrManagerReadSession`）对群管理员开放；人设库写入、调试试演、记忆等其余接口仍是 `AdminSession`，user 会话打到会 403。群管理员的这些修改经 `manager_audit.note_manager_change` 记进群管代办操作记录。`is_guest_view` 对 user 也返回 true，关系数据按访客口径裁剪。

## 文件地图

| 文件 | 职责 |
|---|---|
| `app.py` | 组装 FastAPI：`include_router` 所有路由、挂载静态资源、SPA 回退 |
| `config.py` | `WebUIConfig`（`WEBUI_*`）、路径常量、`DIST_DIR` |
| `auth.py` / `auth_routes.py` | 会话与登录/登出端点 |
| `deps.py` / `route_helpers.py` / `route_models.py` | 共享依赖、小 helper、请求体模型 |
| `service.py` | 查询与写入服务层（最大的文件）；路由尽量薄，逻辑放这里 |
| `hub.py` | 单进程 WebSocket 状态广播（`/stream`），前端 `api.ts` 订阅 |
| `overview_routes.py` | 概览与插件摘要（含子插件加载报告） |
| `groups.py` / `users.py` / `directory.py` | 群、群成员、用户管理。列表与统计查询在 `directory.py`（群/成员/用户的筛选排序 + 当前页补统计、`/groups/summary`、`/users/summary`、`/groups/{id}/overview`、`/groups/{id}/overrides` 成员覆盖一览、`/users/{id}` 档案与所在群明细）；批量写入 `POST /groups/batch/features`、`/groups/{id}/members/batch/features`、`/users/batch/features`（单事务、上限 100、逐条 hub 通知），`POST /groups/{id}/features/reset` 默认不动 group_agent，`DELETE /groups/{id}/members/{uid}/features` 清成员覆盖。注意 `GlobalUserFeature`（“私聊功能”）只在私聊生效，群聊权限链不查它；`users.py` 另有 `/users/{id}/affinity`（好感余额/来源/流水/各群签到，`POST …/adjust` 手动加减，记 `manual` 流水）与 `/users/{id}/private-agent`（私聊 Agent 状态、`PATCH` 暂停/恢复自动回复、`DELETE …/memories[?key=]` 删私聊记忆，不碰群记忆）；后两者只经 `../affinity.py`、`../private_chat_bridge.py`，`yawn_agent` 只在 try 里懒导入（小助手任务、虚拟电脑用量、私聊人设摘要），没加载时给空 |
| `agent.py` + `agent_*_routes.py` | 群聊 Agent：配置、人设与人设库、记忆、隐私、关系、消息、调试/dry-run；共用过滤在 `agent_route_helpers.py` |
| `audits.py` | Agent 工具审计与 WebUI 操作审计（`web_admin_audit`） |
| `games.py` | 狼人杀/跑团对局列表、详情、事件日志与回放（狼人杀快照的新字段一律 `getattr` 容错，玩法子插件先后上线都不报错） |
| `werewolf_admin.py` | 狼人杀管理台只读端点：`/games/werewolf/meta`（板子/角色/配置/命令）、`/stats`（战绩聚合，纯函数 `compute_stats`）、`/history/{id}`、`/replay/{回放编号}` |
| `rpg_modules.py` | 跑团模组库只读投影 |
| `fanqie.py` | 番茄下载任务管理 |
| `environment.py` / `environment_routes.py` | 根 `.env` 脱敏读取与原子写入、配置体检（`diagnostics`）、锁门保护、LLM 连通性测试、`/system/status` 与 `/system/restart`（仅 `YAWNBOT_SUPERVISED=1` 时可用：SIGTERM 后由容器 restart 策略拉起） |
| `environment_schema.py` | 纯函数：从目录默认值/说明推断类型、范围（如“1-168”“最大 120”）、格式（秒/字节/列表），写入校验与 Token 强度提示；前端 `environment-fields.ts` 镜像同一套规则 |
| `environment_catalog.dotenv` | 「环境配置」页的完整配置项目录（**不是** `.env.example`） |
| `guest_access.py` / `guest_access_routes.py` | 持久化访客访问策略 |
| `group_manage_routes.py` / `manager_audit.py` | 群管理员网页代办群管理 `/me/groups/{id}/manage*`（状态、成员、公告、操作记录、预览、执行、群主改策略）与运维只读 `/groups/{id}/manage/audit`；业务全在 `yawn_agent/adapters/qq/group_manage.py`，和私聊工具共用 |
| `self_service_routes.py` / `user_account_models.py` / `user_scope.py` | QQ 个人账号的 `/me`：资料、改密码、退出所有设备、登录设备 `/me/devices`（列表、`DELETE /me/devices/{id}` 下线一台、`POST /me/devices/logout-others`）与登录提醒 `PUT /me/security/login-alert`、我管理的群（详情/功能开关，Agent 开关同步 `agent_config`）、私聊人设（读写/预设/模板/重置/撤销，受私聊人设策略约束，`by=self`）；群管理员身份判定与缓存 |
| `schedules.py` | 「定时任务」管理页：状态/任务列表与详情/手动新建（以某位群成员名义，不受数量上限）/编辑（`revision` 乐观锁，409）/暂停恢复取消/立即执行（后台）/批量/规则预览/运行记录（`channel` 合并私聊提醒）/策略（含 7 项私聊与跨端）/所有人的私聊提醒 `/schedules/private*`（查看、暂停恢复删除），全部仅管理员；表未迁移时只读接口返回 `ready:false`，写接口 503 |
| `me_space_routes.py` | QQ 个人账号「我的空间」2.0：`/me/dashboard` 今日概览；`/me/assistant/*` 待办/笔记/倒数日/心情（读写 `private_organizer`，文本走 `clean_text`）；`/me/chat` 私聊偏好与暂停；`/me/offers` 主动提议开关/频率/免打扰/屏蔽类别；`/me/tasks` 后台小助手。个人数据都在 `private_store` JSON，无迁移；写完 `hub.notify_change("user_private_agent", uid)`；ToolError not_found→404、quota→429、其余→422 |
| `me_insight_routes.py` | `/me/memory*` 私聊记忆增删、全部忘掉、清回顾、墓碑（`drop_tombstone(by="self")`）、群私互通 `PUT /me/memory/link`（只能选自己在的群，`memory_link.set_share_groups`）；`/me/affinity`；`/me/joined-groups`；`/me/chats*` 列表/搜索/分页（`before`/`after`/`around`，meta 带 `hasNewer`/`after`）/改名/软删/导出（`format=txt|md|json`）；`/me/games` 狼人杀个人战绩（纯函数 `personal_werewolf_stats`，子插件没装时 available=false）；`/me/export` JSON 导出（不含密码与内部字段） |
| `me_hub_routes.py` | 「我的空间」3.0，全部读写自己的数据、无迁移：`GET /me/inbox` 提醒中心（纯函数 `build_inbox`：逾期/今天到期待办、等回答的后台任务、临近倒数日、快断的连签、没签到的群、没领的每日任务、护盾到期、私聊暂停）；`GET /me/search` 搜自己的待办/笔记/倒数日/提醒/心情/记忆/聊天（`search_record`，每类最多 8 条）；`GET /me/calendar` 按月汇总（`build_calendar`）；`POST /me/checkin` 网页签到（一个群或全部，走 `checkin_service`）与 `GET /me/checkin/history`；`GET /me/achievements` 30 个成就（表 `ACHIEVEMENTS`，按真实数据即时计算，首次达成时间记在 `private_store` 的 `web.achievements`）；`GET /me/insights` 每日序列与各群名次（只给自己的名次和人数）；`POST /me/assistant/todos/batch`（完成/延期/改优先级/删除）、`/todos/bulk`（一次粘贴多条）、`POST /me/assistant/clear`（要求 `confirm` 等于栏目中文名）；`GET/PUT /me/ui-prefs` 界面偏好（`private_store` 的 `web.ui`，白名单字段）。好感玩法等可选模块出错时用 `_safe` 降级，不拖垮整个接口 |
| `me_schedule_routes.py` | QQ 个人账号 `/me/schedules`：私聊提醒 + 自己设的群任务（`scope=managed` 加上自己管理的群里别人设的）统一列表（g/p 引用）、详情、预览、新建（私聊或群，群任务 `source_kind=webui_user`）、修改、暂停恢复取消；群任务权限走 `schedule_hub`，写操作记群管代办操作记录 |
| `sandbox.py` | 「代码沙箱」管理页：状态/统计/运行历史/工作区文件/控制台/策略，全部仅管理员；runner 离线时只读接口降级为 200 + `online:false`，写接口 503；文件下载强制 `nosniff` + CSP sandbox，HTML/SVG 强制附件 |
| `web_search.py` | 「网页搜索」管理页：状态（密钥只回显来源与掩码）/策略与限额/今日用量与费用/最近调用/试搜试读/清空缓存，全部仅管理员；试搜计入全站计费统计但不占群配额 |
| `stickers.py` | 「表情包」管理页：库（上传/编辑/启停/审核/批量/删除、按群开放）、发送与收藏策略、偷图策略、今日用量、提示词预览；AI 标注：上传时 `auto` 补名字/标签（`fallback` 是识图不可用时的名字）、`POST /label-preview` 上传前预览、`POST /{id}/label`（预览或写回）、`POST /{id}/undo-label`、批量任务 `/label-jobs`（开始/查看/取消）、批量动作 `undo_label`。全部仅管理员。3.0：删除默认进回收站（`?purge=`/`?block=`）、批量动作扩充（标签/开放群/合集/置顶/权重）、按群单独设置、`GET /prompt-preview` 带场景与菜单每项原因、`GET /resolve` 名字对照 |
| `sticker_admin_routes.py` | 表情包 3.0 的管理接口（挂在 `stickers.py` 之前，同一前缀）：`/insights` 统计、`/misses/resolve` 把没对上的名字设成别名或忽略、`/health` 与 `/health/fix`、`/packs` 合集增删改与成员、`/trash`（恢复/清空，打开时顺手清过期的）、`/blocked` 拉黑名单、`/tags/rename`、`/tags/delete`、`/export`（zip）、`/import`（先预览再导入）、`/{id}/replace` 换图。全部仅管理员 |

## 关联位置（跨目录）

| 后端 | 依赖的业务模块 | 前端页面（`webui/src/`） |
|---|---|---|
| `agent*.py`（`agent_prompt_routes.py`：提示词分段目录、覆盖读写/批量/导出、Trace 完整提示词） | [yawn_agent/](../yawn_agent/CLAUDE.md)（`execution_trace.py`、`prompt_sections.py`、`prompt_capture.py`、`speech_runtime.py` 等）、Agent 相关 [data_models](../data_models/CLAUDE.md) | `agent.tsx`、`agent-panels/`、`agent-workspace/`、`agent-debug/`、`agent-prompts/` |
| `private_agent_routes.py` / `private_agent_models.py` | 「私聊 Agent」页，前缀 `/private-agent`，全部仅管理员：`/prompts/*`（目录、按全局或 `userId` 覆盖/历史/批量/导出、`preview` 用真实资料拼请求、`users` 与 `promote`/清空本人覆盖；只收私聊分段，全局作用域不许 `replaceScope`）、`/captures*`（按用户的请求抓取、暂停、清空）、`/persona/*`（策略、用户列表与统计、单人读写/模板/预设/重置/撤销/锁定/删除/导入导出/存进人设库/复制群人设、批量、编译预览）。写操作由 `app.py` 中间件记审计；改人设时同时通知 `user_private_agent`，用户抽屉的人设摘要跟着刷新。人设库增删改在 `agent_persona_routes._library_changed` 里刷新私聊侧快照，列表带 `privateUsers`，删除返回 `privateUsersAffected` |
| `private_offer_routes.py` | 「私聊 Agent → 主动提议」，前缀 `/private-agent/offers`，全部仅管理员：总览（策略、种类目录、当日用量、每人状态与最近一次检查结果）、`PUT /settings`（整份替换策略，校验失败 422）、`/users/{id}`（门槛、事实、候选与被筛掉的原因、会发给模型的资料、记录、冷却）、`/users/{id}/prefs`（替他开关/跟随默认/间隔/暂停/静音）、`/users/{id}/reset`、`/users/{id}/run`（现在试一次，Bot 不在线 409）。只读写个人数据 `offers` 键与 `data/private_agent/offers/`，聊天记录只读最后一条的时间 |
| `affinity_routes.py` | 好感玩法。管理员：`GET/PUT /affinity/policy`（`{policy}` 整份，校验失败 422）、`POST /affinity/policy/reset`、`GET /affinity/stats`、`POST /affinity/decay/run`、`GET /users/{id}/affinity/perks`、`POST /users/{id}/affinity/items` 发道具、`DELETE /users/{id}/affinity/nickname`。个人账号 `/me/affinity/perks`、`POST gift/buy/use/interact/quests/claim`、`PUT nickname`，写操作回 `{result, quests, state}`；`EconomyError` 映射 409（积分不够/背包空）/429（额度）/403（等级/关闭）/404 |
| `games.py` | [yawn_werewolf/](../yawn_werewolf/CLAUDE.md)（`game_log.py`）、[yawn_rpg/](../yawn_rpg/CLAUDE.md)、`../event_log.py`、`../replay.py` | `games.tsx`、`werewolf/` |
| `werewolf_admin.py` | `yawn_werewolf/roles.py`（`BOARDS`/`ROLE_FACTION`/`GOD_ROLES`/`ROLE_SKILL_TEXT`）、`config.py`、`command_definitions.py`、`models.py`、`../replay.py` | `werewolf/` |
| `rpg_modules.py` | `yawn_rpg/module_schema.py`、`yawn_rpg/modules/` | `modules.tsx` |
| `fanqie.py` | [yawn_fanqie/](../yawn_fanqie/CLAUDE.md) | `fanqie.tsx` |
| `environment*.py`、`environment_catalog.dotenv` | 各插件 `config.py`；文档 [docs/configuration/](../../../../docs/configuration/README.md) | `environment.tsx`、`environment-config.ts` |
| `sandbox.py` | `yawn_agent/sandbox/client.py`、`sandbox_policy.py`；runner 在仓库根 `sandbox/` | `sandbox/` |
| `web_search.py` | `yawn_agent/web_search/client.py`、`web_search_policy.py`、`web_search_output.py`、`tool_handlers/web.py` | — |
| `stickers.py`、`sticker_admin_routes.py` | `yawn_agent/stickers/library.py`、`sticker_policy.py`、`sticker_send.py`、`sticker_labeler.py`、`sticker_intake.py`、`sticker_label_jobs.py`、`sticker_health.py`、`sticker_insights.py`、`sticker_archive.py` | `stickers/` |
| `schedules.py` | `yawn_agent/schedule/store.py`、`schedule_policy.py`、`schedule_runner.py`、`schedule_spec.py`、`private_schedule.py` | `schedules/` |
| `me_schedule_routes.py` | `yawn_agent/schedule/hub.py`、`private_organizer.py`、`private_schedule.py` | `me/MySchedulesPage.tsx` |
| `me_hub_routes.py` | `yawn_agent/private/store.py`、`private_organizer.py`、`../checkin_service.py`、`../affinity*.py` | `me/me-hub-api.ts`、`me/MeShellExtras.tsx`、`me/MySearchPage.tsx`、`MyCalendarPage.tsx`、`MyAchievementsPage.tsx`、`MyInsightsPage.tsx` |
| `groups.py`、`users.py`、`directory.py`、`guest_access*` | `../permission.py`、`../checkin_service.py`、核心 data_models | `group-workspace.tsx`、`directory/`、`guest-*.tsx` |

- 新增插件 `Config` 字段时，要登记进 `environment_catalog.dotenv`，`tests/test_webui_environment.py` 会检查。
- 测试：`tests/test_webui*.py`（`test_webui_spa.py` 需要先构建 `webui/dist`）。改 Agent 部分时另见 [yawn_agent/AGENTS.md](../yawn_agent/AGENTS.md) 的「质量门槛」。
