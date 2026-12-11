# QQ / Telegram 对等矩阵

**QQ 功能不缩减。** QQ 是行为基线。Telegram 接入既有 Agent、提示词、工具和业务服务；不为对等裁剪 QQ。「已接受差异」仅适用于 Telegram 一侧。本页是[路线图 #152][roadmap]的对等矩阵。

**本轮核验：基于 [9a6a9b25][baseline]（含 #385）的本地候选分支；结果见[合包复验](platform-parity-milestones.md)。** ✅ 表示所列场景已对等，🟡 表示仅有部分能力或证据，❌ 表示所列入口未接通，⛔ 是平台硬限制，⏸ 为不纳入。测试使用合成事件和隔离数据，不代表已部署或经真实账号验证。**命令和模型工具是两个入口**：群里输入签到能成功，不等于群 Agent 已能替用户调用签到工具。

## 用户能做什么

| 场景 | QQ | Telegram | 核验依据 / 边界 |
|---|---|---|---|
| 同一实例群签到 | 签到成功，回复本群 | ✅ 同进程同 SQLite 签到成功，回复本群 | [双适配器测试](../tests/test_dual_platform_smoke.py)：相同数字 ID 分别写入两个平台各自的用户、群和签到记录 |
| 群聊 `/Agent隐私` | 自己确认退出或恢复 | ✅ 两个适配器同库工作时，本平台确认不清除另一平台的记忆或待确认会话；恢复不复原已删除数据 | [双适配器隐私契约](../tests/test_platform_parity_agent_privacy.py)，由现有 Python fast tests 自动执行 |
| 私聊换算：1 公里转为米 | 用原工具箱得到 1000 | ✅ 同一执行函数得到 1000 | [双入口算例](../tests/test_telegram_private_tool_execution.py)；QQ 的个人运势不因此开放给 Telegram |
| 好感、商店和群命令 | 原命令和别名 | 🟡 群命令使用同一目录；背包、使用道具、来信按决定只在私聊执行 | [逐一验证群命令及别名的真实分发](../tests/test_telegram_group_affinity_acceptance.py) |
| Agent 对话 | 原私聊和群聊 Agent | 🟡 私聊分级工具、群内提及/回复/唤醒走原 Agent；并非所有工具都已开放 | [私聊工具回合](../tests/test_telegram_configured_tool_contract.py)、[群文字和上下文](../tests/test_telegram_group_agent_dialogue.py) |
| 附件大小 | 不套用 Telegram 限额 | ⛔ 官方云 Bot API 按项目约定：下载 20 MiB，上传照片 10 MiB；其他列入能力表的类型 50 MiB；超限提示 | [逐类型边界和 QQ 例外](../tests/test_platform_media_preflight.py)；不部署本地 Bot API |
| 大语音（官方上限内） | 原语音消息 | ✅ 以原生语音消息发送，不改发文件 | [成功只走 sendVoice、超限只发提示](../tests/test_telegram_generated_voice_delivery.py)、[语音上限](../tests/test_platform_capabilities.py) |
| 表情包 | 原素材库和发送方式 | 🟡 以图片/动图发送；真实 Telegram 贴纸包 ⏸ 本期不做 | [收藏、审核及图片/GIF 发送](../tests/test_telegram_private_sticker_intake.py) |
| 群画像、群 Agent 入场 | 原群设置 | 🟡 必须关闭 Bot 隐私模式，并设其为群管理员；还须有对应群功能许可 | [启动自检](../tests/test_telegram_startup_self_check.py)、[群画像采集](../tests/test_telegram_group_capture.py) |
| 好友闸门 | 原 QQ 好友规则 | ✅ Telegram 对应“已在该 Bot 私聊 /start”，可屏蔽、撤销 | [准入与撤销](../tests/test_telegram_private_start.py) |
| 管理网页与我的空间 | 原账号和访问范围 | 🟡 已有按平台筛选、Telegram 私聊一次性码登录和能力开关界面；不使用 Login Widget、不开放 QQ 空间。DeepSeek 群聊、私聊、文档摘录及音频开关分别配置，见 [#195][config] | [网页登录](../tests/test_telegram_web_login.py)、[管理页](../tests/test_webui_agent_platform.py)、[审计](../tests/test_webui_agent_audit_platform.py)、[能力开关组件](../webui/src/telegram-capabilities.test.tsx) |
| 连接和凭据 | 原 QQ 设置 | ✅ Token 不回显，留空保持；改 Token、代理、轮询/Webhook 后须重启 | [连接配置](../tests/test_telegram_configuration.py)、[设置组件](../webui/src/telegram-settings.test.tsx) |
| 番茄小说 | 原队列、下载命令和投递 | 🟡 Telegram 复用原队列；已授权群可提交并由本人查询原群进度，完成时只在原群提示状态，成品只私发给原请求者，不公开章节或内部错误。仅明确免费公开章节，TG 群入口默认关闭。 | [原队列只发到绑定的 Telegram 用户](../tests/test_telegram_fanqie_queue.py) |
| 私聊与群之间代办、群管 | 原角色、权限和命令 | 🟡 群管确认后可改名、限时禁言、解除本站禁言、移出、撤回 Bot 本人的消息，以及设置可编辑管理员的头衔。双向交接只到同 Bot 的绑定群或本人私聊；导入与撤销限于本人选中的记忆 | [群管注册入口](../tests/test_telegram_group_manage.py)、[私聊转告](../tests/test_telegram_private_relay.py)、[#193][bridge] |
| 游戏、回放、身份链接 | 原狼人杀、RPG、回放及 QQ 身份不变 | ⏸ 狼人杀、RPG、游戏回放不纳入；不做跨平台身份链接 | [路线图决议][roadmap] |

### 已接受差异（拍板 2026-12-05）

下表区分**做法已经确定**和**替代功能已经验证**。私聊可下发附件，不证明群管已能代发文件。

| 场景 | QQ | Telegram | 依据 / 边界 |
|---|---|---|---|
| @全体成员 | 原生 @全体成员 | 已接受差异（拍板 2026-12-05）：用置顶消息 | [测试：置顶刚发出的提醒，失败给出提示](../tests/test_telegram_reminder.py) |
| 群头衔 | 保留原头衔 | 已接受差异（拍板 2026-12-05）：只给可编辑管理员设自定义头衔 | [注册入口与权限](../tests/test_telegram_group_manage.py) |
| 精华消息 | 保留原读写 | 已接受差异（拍板 2026-12-05）：不做 | [路线图决议][roadmap] |
| 群荣誉 | 保留原查询 | 已接受差异（拍板 2026-12-05）：不做 | [路线图决议][roadmap] |
| 合并转发 | 保留 | 已接受差异（拍板 2026-12-05）：不做 | [路线图决议][roadmap] |
| 戳一戳 | 保留 | 已接受差异（拍板 2026-12-05）：忽略 | [路线图决议][roadmap] |
| 群文件 | 保留原群文件操作 | 已接受差异（拍板 2026-12-05）：以文档消息发送，遵守上传上限 | [本人的原始 Telegram 文档与权限](../tests/test_telegram_private_relay.py)，无 QQ 群文件夹 |
| 群主动发言 | 保留原主动参与规则 | 已接受差异（拍板 2026-12-05）：每群约 20 条/分钟，发言更克制 | [限流窗口](../tests/test_telegram_outbound_pacer.py)、[主动参与](../tests/test_telegram_group_proactive.py) |

## 私聊 Agent：35 个叶工具 + 2 个目录入口

QQ 名称来自[原私聊工具族](../src/plugins/yawn_core/yawn_agent/private_tool_catalog.py)，Telegram 列按[模型工具视图](../src/plugins/yawn_core/yawn_agent/telegram_private_text_turn.py)列出。命令、后台任务或网页即使已通过，仍需验证对应模型入口。

| 功能族 | QQ 目录 | Telegram 模型入口 |
|---|---|---|
| 渐进式披露 | `open_tools`、`use_tool` | ✅ 只发现/执行本轮获准的叶工具；[已测发现及拒绝未授权工具](../tests/test_telegram_configured_tool_contract.py) |
| 状态 | `my_status`、`checkin`、`affinity` | 🟡 原私聊工具可读本人签到状态并代本人执行签到，只作用于同 Bot 唯一已授权群；好感仍只覆盖[公开目录](../tests/test_telegram_private_affinity_turn.py)。[私聊注册入口](../tests/test_telegram_private_personal_tools.py) |
| 记忆 | `recall`、`remember_about_me`、`forget_about_me`、`memory_link` | 🟡 可对明确授权给 Agent 的本人记忆执行保存、查询、删除；既有命令记忆仍分区，不交模型；跨群不检索。[同人同 Bot 契约](../tests/test_telegram_private_personal_tools.py) |
| 个人助理 | `notes`、`todos`、`mood`、`chat_prefs` | 🟡 [待办工具](../tests/test_telegram_private_shared_todo.py)可新增本轮明确指定的标题；[明确的私聊文字](../tests/test_telegram_private_agenda_dispatch.py)可查看待办（含全部或已完成筛选）、按编号完成、恢复或删除待办，也可明确添加按北京时间排序的限期待办（不触发提醒），由原整理器处理，不把列表交给模型；[私聊可调整回复长度](../tests/test_telegram_private_agenda_dispatch.py)，命令复用原设置规则，无需模型；[心情工具](../tests/test_telegram_private_read_views.py)只接受本人本轮明确指定的评分或查询范围，复用原整理器；[独立私聊笔记](../tests/test_telegram_private_read_views.py)按本人明示支持保存、查看、搜索、置顶和删除，不读取旧私聊记忆；其余操作未对等 |
| 表情 | `stickers` | 🟡 [按本轮原话搜本人获准素材](../tests/test_telegram_private_sticker_search_turn.py)；本人明确说「发我的表情：名称」时，同一工具可走原发送选择与限额，只向原私聊发送唯一匹配的已批准素材；查询不会发送 |
| 定时 | `reminders`、`schedules`、`countdowns` | 🟡 [日程只预览](../tests/test_telegram_private_schedule_preview_turn.py)、[提醒查询](../tests/test_telegram_private_read_views.py)；本人可通过[私聊命令](../tests/test_telegram_private_reminder_create.py)创建单次、每天、工作日、每周或每月提醒，也可用原 QQ JSON 时间规则（间隔、年度、cron、时段、起止、跳过日期及最多次数）创建和改期，普通提醒仅发本人私聊通知；也能按编号改期、修改内容（不改变原时间或能力授权）、暂停、恢复、取消或仅延后本次，并用本人私聊的 `/提醒 历史 编号` 查近期运行；一次性提醒结束后也能从原 QQ 调度回执查时间和状态，不回显原文（短月没有对应日期时跳过；改期不会自动恢复暂停中的提醒）；[倒数日可通过命令或本人在同一私聊明示新增、查看与删除](../tests/test_telegram_private_countdowns.py)，不发送提醒；本人明确说「查看我的私聊提醒」时，模型可用原提醒列表读取本 Bot 的待发标题和时间，不读提醒正文、不写记录；本人可用「/提醒 到点摘要」明示要到点整理本条原文，由原 QQ 定时提示词驱动的私聊纯文字回合处理，无工具、历史或外部操作，无法生成或定时回合异常时回落为原提醒，不影响同批其他提醒；如本人改用「/提醒 到点用小工具箱」，同一调度流程可使用 QQ 小工具箱无状态操作后回复本人，仍不联网、不读文件或开启其他工具。到点 Agent 与同一 Bot 的普通私聊共用 QQ 回合锁，等待期间改期不会发旧结果。通过「/提醒 到点委派」可在到点时运行原 QQ worker 处理明确指定的文字目标，计入同一后台任务额度；只有明确写「到点委派[toolbox]」的记录可让 worker 使用原小工具箱；明确写「到点委派[todos]」还可改为只读本人按 QQ 规则排序的最多十条未完成待办，发送前重新检查授权，不能修改待办；`到点委派[todos,toolbox]` 可明确同时授权两项，不能联网、读文件、访问其它聊天或操作外部服务；不是全部定时 Agent 能力。[到点契约](../tests/test_telegram_private_reminder_delivery.py) 私聊还可用 `/提醒 到点委派[web_search] 名称 \| 时间规则 \| 关键词` 明示授权；每次只复用 QQ 搜索一次，计入同一私聊搜索额度，不开网页、不改词，只回复本人。同一入口的 `到点委派[web_fetch]` 复用 QQ 工具读取固定公开网页首段，只回复本人；不能换网址或读取其它链接。也可明确写 `到点委派[computer_files]`，由同一个 QQ worker 只读本人指定的一个收件箱文本附件届时的前 4000 字并摘要，不改文件、不联网，只回复本人。 |
| 联网 | `web_search`、`web_fetch` | 🟡 [授权、配额及撤销](../tests/test_telegram_private_web_search.py)有覆盖，未认定两端所有配置组合对等 |
| 虚拟电脑 | `run_code`、`computer_files`、`computer_kits`、`computer_do`、`toolbox` | 🟡 [原 runner 的离线执行](../tests/test_telegram_private_computer_execution.py)、本人工作区目录/状态和工具箱子集；不复制 QQ 工作区或权限 |
| 后台任务 | `delegate_task`、`delegate_project`、`tasks` | 🟡 本人确认后，私聊可用原 QQ 小工具箱计算算式、计算日期间隔，或将本条原文交给原 QQ worker 按本人目标处理。项目可用原 QQ 的成员与依赖结构，保留旧的整理命令作为简写；确认前展示目标和依赖，之后用原 QQ 校验、配额、调度与汇总。根成员只接收本条原文，依赖成员只接收其前置成果或失败说明；按原 QQ 调度提前启动已满足依赖的成员，并共用 QQ 全局和单人并发限制；单个成员失败不终止整个项目，最终复用 QQ 的成员报告。可用 `/后台任务` 查询进度、结果和取消；经本人授权的文字单任务也走原 QQ 追问和续做：可在本人私聊用「结果」查看一次追问，再用 `/后台任务 回答 t1 内容` 接续，不重复计额度；取消、到期或重启后不可自动重跑。续做保留原授权；工作区状态任务在本人补充、模型调用和查询结果时都重查授权，结果不能交给后续任务。项目和定时任务不接追问。即时文字单任务可用「结果」查询原 QQ worker 报告的步骤进度，只显示计数，不自动推送。已启用私聊主动发送时，在原确认命令末尾加「通知」可收到本人任务完成或需要补充的状态，不自动发送问题或成果正文；本人也可通过 `/后台任务 继续 t1 新目标` 明示继续同一私聊已完成的文字任务，确认后复用 QQ 的上次结论和要点，不传文件或开放工具。本人可在单任务开头写「后台用小工具箱 目标：原文」，或在项目成员定义中明示 `tools: ["toolbox"]`；仅确认后，这件任务或该成员才能调用原小工具箱的无状态操作；单任务可用「后台用工具[schedules,toolbox] 目标：原文」指定同一组能力；项目成员用 `tools` 列出。两处的 `schedules` 都只复用 QQ 时间规则预览，不创建、读取或发送提醒。 单任务或项目成员也可在已开通本人隔离工作区时明示使用 `computer_files`；只询问原 QQ 电脑工具的可用状态，不传文件名、用量或文件内容，不开放读写和执行。本人亦可明示后台查看自己的隔离工作区，仅调用原电脑工具列文件名和大小，不经模型、不读正文；私聊单任务可用「后台用工具[web_search] 查公开资料：搜索关键词」预览；本人确认后，原 QQ worker 只按这组词调用原搜索服务一次，共用本 Bot 私聊搜索额度。只使用搜索摘要，不打开网页；模型改词、未实际搜索或撤权时不会交付搜索结果。结果只能在同一获准私聊用命令查阅。项目可为指定成员填写 `tools:["web_search"]` 和固定 `query`，须在项目预览逐项确认；前置成果不会成为新的搜索词。私聊定时可明确登记固定搜索词；亦可本人确认单个 inbox 文本附件，由原 QQ 文本读取器与 worker 处理前 4000 字，结果只在原私聊查阅。项目的无依赖成员可用 `file_ref` 明确指定各自的一份附件，后续成员只收到原 QQ 依赖传递的成果；项目不可同时开放联网。即时单任务可经本人确认复用原 QQ 虚拟电脑，把指定 CSV 转成 XLSX 或生成 PNG 图表；本人在同一私聊用 `/后台任务 附件 t1` 领取本次生成且未变更的原件，不自动上传。项目可用同一 QQ 能力先转 XLSX，再由明确依赖转换成员的图表成员读取未变更的 XLSX 生成 PNG；项目不能联网。私聊定时也可明示固定 CSV 和转换／作图参数，到点复用同一电脑能力并把新附件发回本人；群定时也支持由实名管理员确认固定的本人群收件箱 CSV 和转换或作图参数，产物只回原群。通用工具委派仍未完全对等。[注册入口、重绑定及撤权](../tests/test_telegram_private_background_tasks.py)、[登记][parity] 即时单任务也能在原生确认后用 `todos` 只读本人最多十条未完成待办，或明确同时开放 `toolbox`。与到点委派共用原待办视图；相关结果只能由本人用结果命令查看，不得作为新任务输入。 项目可把同一待办权限给指定成员，后续只接收成员成果，不允许含待办的项目联网。 即时任务及指定项目成员还可确认一个公开网页 `web_fetch`，复用原 QQ 抓取正文并沿用同一额度，读取首段，不打开其它网址；结果同样只由本人用命令查询。 |
| 群与桥接 | `group_recent`、`group_bridge`、`group_manage` | 🟡 私聊可预览绑定群的转告和代改名，须原人引用同 Bot 的预览确认。另行授权后，管理员明确问「绑定群最近聊了什么」才可读取同 Bot 的近期群摘要；逐条核对贡献者权限，不读原始会话。[桥接回归](../tests/test_telegram_private_relay.py) |
| 账号与设置 | `my_persona`、`webui_account`、`offers`、`my_data`、`list_commands`、`feedback`、`bot_status` | 🟡 命令工具只列当前私聊可用命令；本人可读取已录入的私聊人设、数据计数与提议配置/统计，可用 `/私聊人设 模板名` 或 `/私聊人设 默认` 沿用 QQ 内置模板、次数限制和变更记录；只对当前 Bot 的私聊生效，不读 QQ 人设库。Telegram 管理员只可获经白名单裁剪的运行状态。网页登录问法仅通过原 `webui_account.guide` 返回已配置的 Telegram「我的空间」入口和 `/网页登录` 步骤；Agent 不申请、不读取验证码，不开放 QQ 密码或设备管理。不是明文导出。[授权视图](../tests/test_telegram_private_read_views.py)、[私聊契约](../tests/test_telegram_private_personal_tools.py) |

## 群 Agent：76 个工具

QQ 名称来自[原群工具注册表](../src/plugins/yawn_core/yawn_agent/tool_registry.py)。[Telegram 群绑定](../src/plugins/yawn_core/yawn_agent/telegram_group_capabilities.py)在原 QQ 注册表的名称、参数和工具回合不变的前提下，只投影当前 Bot、群、操作人实际获准的操作。❌ 表示这里缺少模型入口，不代表同类命令完全不可用。仅供 Telegram 生成群电脑原能力预览的 `computer_do` 绑定是适配入口，不计入 QQ 群的 76 个工具；实际执行仍复用 QQ 文件能力。[提案与确认契约](../tests/test_telegram_group_agent_schedule.py)。

| 功能族 | QQ 目录 | Telegram 群模型入口 |
|---|---|---|
| 群资料 | `get_group_info`、`get_group_honor`、`set_group_name` | 🟡 能查本群名称、人数；改名须群管核对并确认预览；群荣誉按上表不做。[只读契约](../tests/test_telegram_group_agent_read_tools.py)、[群管测试](../tests/test_telegram_group_manage.py) |
| 成员 | `get_group_member`、`find_group_member`、`list_group_admins`、`list_group_members`、`set_group_card`、`set_special_title` | 🟡 可按 ID 查本群获准成员，排除匿名管理员和机器人，并在返回前重查授权；本人明确询问时，由原工具列出本群非匿名、已授权的管理成员。「查找成员：名称」只从本群已有登记中找候选，重新核对成员身份和授权后用原 QQ 匹配排序；管理员明确说「查看本群成员列表」时，原成员列表工具最多核查八位已登记成员，返回仍在本群且未关闭 Agent 查询的显示名，不返回账号 ID。[TG Bot API](https://core.telegram.org/bots/api#getchatadministrators) 不提供全群名册；模型设置头衔仍未接齐。[注册入口与匿名隔离](../tests/test_telegram_group_agent_read_tools.py)、[登记][group] |
| 历史 | `get_message`、`get_recent_group_messages` | ✅ 原工具可查当前 Bot 此群的近期文字和其中单条消息；不返回退出、其它 Bot 或非文字来源。[历史契约](../tests/test_telegram_group_agent_read_tools.py) |
| 工具发现 | `discover_tools` | ✅ 原目录仅发现当前 Bot、此群和发言人获准的工具。[能力层注册入口](../tests/test_telegram_group_capability_layer.py) |
| 记忆 | `search_group_memory`、`note_our_bond`、`remember_about_me`、`forget_about_me` | 🟡 可搜索本 Bot、本群且成员仍同意的摘要；也可明确记住或删除本人在本 Bot、本群的一条画像，复用原 QQ 校验；不跨群、不写私聊，也不禁止未来从新消息重新提取。其它写入能力仍另验。[历史记忆隔离](../tests/test_telegram_group_scoped_memory.py) |
| 画像与关系 | `get_person_profile`、`list_user_relations`、`record_user_relation`、`get_my_relationship` | 🟡 原画像与关系工具接到当前 Bot 和群：只查本人、本人原生点名或回复的成员；写关系须本人明确要求，Bot 羁绊只返回本人。旧未标记的 Telegram 画像不作依据。[注册入口及兼容升降级](../tests/test_telegram_group_profile_tools.py) |
| 签到与好感 | `checkin_for_me`、`get_my_checkin`、`my_affinity`、`affinity_action`、`affinity_moment` | 🟡 已接本人签到状态、签到及合规好感查询和操作；不开放背包、使用道具及来信，独立回忆工具仍待覆盖。[注册入口](../tests/test_telegram_group_capability_layer.py) |
| 与私聊互通 | `move_to_private`、`add_to_my_assistant`、`my_private_followups` | 🟡 群可把经确认的说明交给发言人本人的同 Bot 私聊；只显式共享本人所选的一条记忆，不批量互读。[群与私聊测试](../tests/test_telegram_private_relay.py) |
| 表情与反应 | `search_reactions`、`save_sticker`、`steal_sticker`、`my_stickers`、`react_to_message` | 🟡 可查本 Bot、本群明确批准的表情；只在发言人明确请求时以原生图片或动图发一条，本群管理员可回复自己此前发在同群的单张原始照片或 GIF，@ Bot 并明确写「收藏表情 名称」，复用 QQ 入库，只写同 Bot、同群的已配置表情库；不自动识图、不偷取、不跨群或读取私聊素材。[本群隔离契约](../tests/test_telegram_group_media_computer_ports.py) |
| 消息 | `send_message`、`send_forward` | 🟡 可回复群文字；可按明确发言人的请求用原工具发一条批准的表情；通用模型发消息尚未开放。合并转发按上表不做。[群回复](../tests/test_telegram_group_agent_dialogue.py)、[表情发送](../tests/test_telegram_group_media_computer_ports.py) |
| 公告 | `list_group_notices`、`create_group_announcement`、`delete_group_notice` | 🟡 复用群管的权限、限额和审计；本人确认后，原生发布、可选置顶和撤回；只查同一 Bot 发在本群的已核对回执，不查他人置顶或完整历史。[注册入口和撤权](../tests/test_telegram_group_agent_notices.py) |
| 精华 | `list_essence_messages`、`set_essence_message`、`remove_essence_message` | 已接受差异（拍板 2026-12-05）：不做；[登记][roadmap] |
| 群管 | `list_muted_members`、`mute_member`、`unmute_member`、`recall_message`、`recall_bot_message`、`kick_member`、`set_whole_group_mute`、`set_group_admin` | 🟡 原群管权限+当前机器人权限+本人确认；只支持适配的操作，不提供撤回他人任意消息、全群禁言或把普通成员设为管理员。[群管测试](../tests/test_telegram_group_manage.py) |
| 文件 | `list_group_files`、`search_group_files`、`get_group_file_space`、`list_agent_files`、`get_group_file_link`、`create_group_folder`、`delete_group_file`、`move_group_file`、`rename_group_file`、`delete_group_folder`、`send_file` | 🟡 用文档消息替代群文件：本人可确认转送其原始文档，超限明示。本人在原群回复自己发的文档并明确说「导入这份群文件」，可由原工具存到离线电脑收件箱。群管理员明确指定自己当前群的离线电脑产物 `发送文件：sandbox:out/result.csv` 后，原 `send_file` 入口沿用群白名单与配额并生成预览；本人回复确认后，仅上传未变动的原文件到本群。不开 QQ 文件库、任意链接或群文件夹。[群产物确认测试](../tests/test_telegram_group_agent_schedule.py)、[转告与文档测试](../tests/test_telegram_private_relay.py) |
| 虚拟电脑 | `run_python`、`run_shell`、`list_sandbox_files`、`read_sandbox_file`、`delete_sandbox_file`、`sandbox_info`、`import_attachments`、`list_chat_attachments`、`import_group_file` | 🟡 复用 QQ 的文件工具和离线检查，只查看当前 Bot、群、发言人的隔离产物；启用原沙箱「仅管理员」策略时，以 Telegram 当前群的实名群主/管理员身份为准，无法验证不开放；空工作区也可查状态，不返回文件列表或创建工作区；本人明确指定文件时可删除，也可列本人本条原始群消息的附件元数据；附一份 TXT、MD、CSV、TSV、XLSX、PDF 或作为文档发送的 PNG/JPG 并 @ 本 Bot 写「文件入箱」可存入本人隔离收件箱（不覆盖、不把内容交给模型）；不读取历史，转发不能授权；群内另启用 `TELEGRAM_GROUP_AGENT_SANDBOX_PYTHON=1` 后，实名管理员可当轮明确提供 Python 片段（「运行 Python」后另起一行放 Python 代码块）；只运行该片段一次，沿用 QQ 群沙箱配额，并强制使用当前 Bot、群、成员的离线工作区。如果原请求明确写「运行 Python 并回传 out/文件名」，也可经原 Telegram 群文档通道发送此轮新生成、准确点名的一份产物；旧文件、其它产物和撤权后的结果不发。没有 Shell、网络、任意路径、定时执行任意代码或自动运行模型生成的代码。另开群电脑提案开关后，实名管理员可用「/群电脑 提案」或在本轮明确点名一个 CSV 请求作图／转换，让 Agent 生成原能力的固定参数预览，只有在原群回复本 Bot 的预览确认才执行并回传，不接收任意模型代码。已另开启群定时文件开关时，实名管理员可确认固定的 CSV 转换或作图，使用同一离线工作区，产物只回原群。[本群隔离契约](../tests/test_telegram_group_media_computer_ports.py) |
| 联网 | `web_search`、`web_fetch`、`web_search_info` | 🟡 复用原检索工具；查询必须是发言人明示的词，抓取仅限明示网址或本轮检索条目，保留原策略、公开网址限制及配额。[能力层入口](../tests/test_telegram_group_capability_layer.py) |
| 定时 | `schedule_task`、`list_scheduled_tasks`、`update_scheduled_task`、`cancel_scheduled_task` | 🟡 复用原规则和群提醒：模型只能提议，真人回复本群原预览后才能增删改停；支持单次、按日周月及 cron。选择 `mode=agent` 后，只有本人回复原预览确认才登记到 QQ 原定时任务表，原调度器到点唤醒同群 Agent 并经原 Bot 回复；默认只处理任务说明；群上下文和定时群上下文均开启才读取同群同 Bot 的近期文本，尊重成员退出与保留期。默认无工具；管理员确认以 `用[get_group_info] ` 开头的任务并单独启用定时只读权限后，可复用原工具查询同群名称和人数；另可确认以 `用[web_search] ` 开头的固定搜索词，到点只按其调用原群搜索一次，不抓取页面；也可明确确认 `用[web_fetch]` 加一个完整公开网址，只由原 QQ 工具读首段，结果只回本群，不进回执摘要。不开其他工具或 @ 成员。通过 `/定时提醒 Agent 列表` 查看本人同群同 Bot 的 `A编号`，并以该编号预览修改、暂停、恢复或取消；不会与普通提醒编号混用。尚非完整的 QQ 群定时 Agent 对等。[端到端提醒契约](../tests/test_telegram_group_agent_schedule.py) 确认 `用[list_group_admins]` 后也可复用原群管理员工具；仅同群已授权且非匿名成员，结果不写进回执摘要。 |

### 早期基线的离线核验

下面的组合在早期 [a168b23][historical-baseline] 上得到 **123 passed**，只作历史参考。本轮运行见[里程碑离线核验](platform-parity-milestones.md)。

```bash
# Bash，从仓库根目录运行
ENVIRONMENT=prod LOCALSTORE_USE_CWD=true RPG_AI_ENABLED=false WW_AI_ENABLED=false \
  uv run --python 3.10 pytest -q \
  tests/test_{dual_platform_smoke,platform_capabilities,platform_media_preflight,private_tool_catalog}.py \
  tests/test_telegram_{group_affinity_acceptance,generated_voice_delivery,group_agent_dialogue,group_agent_read_tools,group_proactive}.py \
  tests/test_telegram_{configured_tool_contract,private_tool_execution,reminder,outbound_pacer,web_login}.py \
  tests/test_webui_{agent_platform,agent_audit_platform}.py
```

## M4–M10 收尾记录模板

[已有里程碑离线核验索引](platform-parity-milestones.md)列出历史证据、可复验测试和未覆盖场景。

每个里程碑在自己的 issue 或 PR 留一条记录，引用本矩阵中的行，不另建矩阵：

1. 写明里程碑、提交 SHA、执行日期和本次核验场景。
2. 列出隔离环境中 QQ / Telegram 的输入、预期、实际回复或状态变化，附对应测试或 CI。两端不同的，指明已接受差异。
3. 附同一个提交的 QQ 回归结果；列出跳过、未执行及缺失项，不算作通过。
4. 写明下一项和依赖议题。[群工具 #188][group]、[群管/桥接 #193][bridge]和[按平台配置 #195][config]的结项，不等于其余模型工具全平台对等。

已验收里程碑的历史证据见[路线图][roadmap]；这个模板不是对 M4–M10 的追认。本基线的 [CI](../.github/workflows/ci.yml) 运行 Python 和 Telegram 契约测试；每个已对等、部分对等或平台限制行都必须链接一项可运行的测试，不能只链接议题。明确不纳入或已接受差异可引用原决议。登记中的未完成项不等于通过。每条功能 PR 应更新**实际改变的行**和对应测试，不能仅引用整个目录就标 ✅。🟡 行中的未开放操作仍是缺口；把整行从 ❌ 改为 🟡 不表示已经完成全量对等。

[baseline]: https://github.com/Wohaokunr/yawn_bot/commit/9a6a9b25e510a090aa3ab03d0a22cc5a5e1d8eef
[historical-baseline]: https://github.com/Wohaokunr/yawn_bot/commit/a168b23fbbdb086e50bb2e52d05d143b8886fcf0
[roadmap]: https://github.com/Wohaokunr/yawn_bot/issues/152
[group]: https://github.com/Wohaokunr/yawn_bot/issues/188
[bridge]: https://github.com/Wohaokunr/yawn_bot/issues/193
[config]: https://github.com/Wohaokunr/yawn_bot/issues/195
[parity]: https://github.com/Wohaokunr/yawn_bot/issues/197
