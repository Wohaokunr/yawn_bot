# #197 | Telegram 26 项联合复验

2026-12-12 UTC，基线 `294f41d` → 首轮代码 `001284d` → 第二轮代码 `95ca9dd` → 第三轮代码 `e082ecd` → 本轮 `e480ccc`。下列行号指基线的[对等矩阵](platform-parity.md)。逐行按原命令或已注册工具的行为验收；列出工具不等于能用。只复核本地实现，未推送、部署或使用真实账号。**#197 和 M10 均开放。**

## 整行通过（6）

| 行 | 场景 | 核验到的行为和边界 |
|---:|---|---|
| 14 | 场景 · 好感、商店和群命令 | 原命令及别名、开关与权限一致；群内商店、送礼、兑换和领奖按本群结算，背包、使用道具、来信按 #146 转至本人私聊。此处只核验命令，Agent 交易和跨群任务另列。 |
| 23 | 场景 · 番茄小说 | 私聊、获准群可搜索，选阅读榜或新书榜、频道、分类，按序号或官方书籍 ID／书页／阅读页定位。复用 QQ 目录、选章或全书规则；仅限明确公开、未锁定的免费章节。本人引用预览确认后重核目录与授权，只入原队列一次；成品仅私发请求者，群里不发正文。支持任务列表、取消、重试、重发和确认删除。 |
| 49 | 私聊 · 状态 | 本人可查好感进度、来源、变动、等级、商店与任务，以及绑定群签到概况、本人排名和代签到。可明选同 Bot 获准群，群流水不进私聊。送礼、兑换、用道具、称呼、互动、缘分均须回复预览确认；只用选定群的虚拟签到积分。扣款与待同步背包同一事务提交；中断后用 `/核对好感操作` 恢复，不重放动作，冲突时暂停。本人用 `/私聊心动 开启` 明确许可后，Agent 可在普通私聊自主调用原 QQ `moment`；限额、冷却、原因校验和待同步记录沿用原逻辑，直接要求加分不执行，关闭即停。可在一条消息中点名多个同 Bot 已授权群合查签到或代签；不默认扫群，签到榜只回本人的名次。 |
| 52 | 私聊 · 表情 | 本人逐图授权，可暂存、列出和清空最近十分钟最多四个候选，按序号或原图收藏。复用 QQ 名称、标签、描述校验；仅本人明确要求识图并开启视觉能力时才送选中的一张图命名，入库待审。保留搜索、发送、列表、统计、改名、删除和保护开关，不自动收取聊天图片。 |
| 54 | 私聊 · 联网 | 原 `web_search` 和 `web_fetch` 共用授权、公开网址与额度检查；本人好感加成按平台内部身份计算，关闭时不加，TG 每日上限仍为 100。请求及交回前重查权限，撤权后不交回或补发已计费请求。 |
| 81 | 群 · 联网 | 原搜索支持本人明示的站点、排除站点、语言、起止日期、条数和全文选项；全文需相应开关。抓取限明示公开网址或本轮结果，原管理员策略按本群实时身份复核。原工具定义中的 `web_search_info` 返回可用性、本人及本群配额和检索语法；不向群披露全局费用。 |

群联网以 [QQ 工具说明](../src/plugins/yawn_core/yawn_agent/tools/registry.py) 的可用性、本人及本群额度和检索写法为准；QQ 实际回包还附带全局费用，Telegram 不向群公开这个额外字段。此处是权限差异，不是 Telegram 平台限制。联网通过不代表委派和定时获得无限制联网权限。

## 仍部分兼容（20）

| 行 | 范围 | 已具备 | 具体差异 |
|---:|---|---|---|
| 15 | 场景 · Agent 对话 | 私聊分级工具和群提及、引用、唤醒仍进入原 Agent；回合可使用下列新增权限。 | 完整工具集仍受下面各行缺口限制。 |
| 24 | 场景 · 私聊与群之间代办、群管 | 私聊可查本人在明选群的同 Bot 代办记录。同 Bot、已授权群可代问、转告、代改群名和管理本人发布的公告；多群可用 `群=负数群ID` 指定，发送须引用本人预览确认。群内新增对被引用成员消息的撤回和可恢复的全员禁言。 | 管理员任免、完整私聊代管及群转私聊自动续办仍不齐。 |
| 50 | 私聊 · 记忆 | 可存查删本人授权的 Agent 资料；保留互通设置、单群静音、摘要开关、单条共享及撤销。仅本人逐条回复纯文字授权后，本 Bot 才可跨会话检索这些原文。本人私聊可同时点名最多五个已互通的同 Bot 群合查本人资料；引用原预览确认，逐群复核权限和条目，任一撤权整批拒绝，按项防止自动重提取。命令记忆不交给模型。 | 旧 `ChatSession` 无接收 Bot 标识，不以用户号猜测归属；缺未经逐条授权的旧私聊窗口外检索和 `include_groups` 全域联删。 |
| 53 | 私聊 · 定时 | 固定搜索词和公开网址可明确合用，并可选本地小工具箱；每项联网工具只读一次，不追随结果链接，缺任一项的真实结果即不交付摘要。本人可确认 `到点委派[notes,todos]`，按明示关键词查原笔记并只读未完成待办，还可组合时间预览和小工具箱。 | 仍是明确授权的工具组合，未覆盖原定时回合全部允许的工具。 |
| 55 | 私聊 · 虚拟电脑 | 可确认新建 `out/` 子目录，以及向嵌套目录复制或移动任意后缀的普通文件、在同目录改名。本人可查空间、按名搜索、查子目录直属文件；确认复制最多四份普通文件，合计 4 MiB；移动和改名一次仅一个文件，校验源与目标。 | 仍缺完整工具箱、目录树移动和删除和原电脑全套执行操作；文件传输不按后缀筛选。 |
| 56 | 私聊 · 后台任务 | 固定搜索词和公开网址可明确合用，并可选本地小工具箱；每项联网工具只读一次，不追随结果链接，缺任一项的真实结果即不交付摘要。即时委派和项目成员可在确认后组合本人笔记、待办、时间预览和小工具箱；沿用原 worker 的步骤结果、额度及权限复核。 | 尚非完整 worker 工具集；个人记录不能与联网或文件执行混用。 |
| 57 | 私聊 · 群与桥接 | 启用群管后，私聊 `/查看我的群代办记录 群=-123` 只回本人经此 Bot 在指定群的最近十条可验证动作、时间及状态，不含正文、他人操作和无 Bot 归属的旧记录。转告、代问、代改群名及新增的代发公告、凭本人回执撤回公告须引用预览确认；`/查看我的群公告` 仅本人可见。另行授权的管理员可查已同意贡献者的绑定群摘要。 | 未覆盖原私聊代管中的群成员处置、群待办、全群审计和完整近期会话查询。 |
| 58 | 私聊 · 账号与设置 | 本人可查本 Bot 的“我的空间”会话数、选择登录提醒、引用预览确认下线并作废未用码，查私聊保留轮数和获准的后台、联网及电脑额度，不读凭证。 | 当前计数不是完整历史；未接全量导出、清除、统一反馈转交及 QQ 式设备管理。 |
| 66 | 群 · 群资料 | 同一 QQ 工具投影群名、当前人数、Bot 角色；原群确认改名。 | 缺最大人数，现有平台资料不返回此值；未当作已接受差异。群荣誉按既定决议排除。 |
| 67 | 群 · 成员 | 可核验本群已登记且仍授权的成员和管理员，按原生引用为可编辑管理员设置头衔。 | 无全群名册或普通成员群名片设置；不能以已登记成员替代全体。 |
| 70 | 群 · 记忆 | 仍获准的同群摘要可查；本人可按内容、类别或一次性清除本群画像，保留管理员资料，关系另删。本人还可从私聊合查并确认删除本 Bot 私聊与至多五个点名、已互通且仍授权的绑定群内的本人资料，群成员、接收 Bot 和权限重新核验。 | 仍须在私聊选定群并确认；群内指令不联删私聊或其他群，尚无 QQ `everywhere` 的跨群和私聊统一遗忘。 |
| 71 | 群 · 画像与关系 | 原工具支持当前发言人明确点名或引用的同群获准成员，关系可写本人原话中的备注，返回时复核两端成员及群昵称。 | 不代写两名第三方关系，不查询他人与 Bot 的私密羁绊。 |
| 72 | 群 · 签到与好感 | 本人可查本群权益、送礼资格、折扣、签到任务；原路执行签到、送礼、兑换、称呼、互动、缘分和心动瞬间；日周签到奖励须本人确认，按本群防重领。 | 群内互动不累计个人任务或全局奖励，尚无完整跨群个人结算。背包、用道具、来信按 #146 仅私聊。 |
| 74 | 群 · 表情与反应 | 开启群视觉和收藏后，当前管理员可明确引用自己在本群的单张原图识图并待审，沿用 QQ 标签校验与原入库；仅同群原申请人仍为管理员时可凭原审核码批准。本人可为已同意收藏的同群原图指定名称、标签、描述；支持本人素材管理、保护、指定消息原生回应和撤销。 | 仍不自动采集或回溯他人素材，仍限指定原生回应。私聊识图授权不向群继承。 |
| 75 | 群 · 消息 | `send_message` 支持同群文字、引用当前消息、整段或分条等原有节奏，核对回执并避免重复发言；可在首段提及请求人，并在尾段发送一项本人引用的原图、原语音、原视频、原动图、已批准表情或骰子；原媒体须单独开启，拒绝替换引用及任意网址。 | 仍不是任意顺序的多媒体段，不代发第三方提及、位置、联系人、音乐或 QQ 专用段；合并转发按决议不做。 |
| 76 | 群 · 公告 | 原群权限、限额、审计及预览确认下发布、可选置顶、查询和撤回；私聊入口另限本人代发的已核实回执。 | 仅同 Bot 本群回执，不含其他发布者或完整历史。 |
| 78 | 群 · 群管 | 实名管理员和 Bot 权限实时复核、本人确认后可禁言、解除本站禁言、移出、撤回 Bot 消息或明确引用的成员原消息。超级群全员禁言记录原默认权限，仅恢复本 Bot 未被其他管理员更改的设置。 | 未开放管理员任免，禁言名单限本 Bot 当前可核实记录。 |
| 79 | 群 · 文件 | 管理员可在本人本群工作区新建目录及复制、移动、改名单份普通文件；须本人引用原预览，执行前重验身份和源文件摘要，不覆盖、不发原件。可按收件箱或产物目录搜索、查个人工作区空间，确认后将原文件送回同一群。 | 不是全群共享盘；仍缺共享库、外链及跨成员的共享文件与目录管理。 |
| 80 | 群 · 虚拟电脑 | 管理员可在本人本群工作区新建目录及复制、移动、改名单份普通文件；须本人引用原预览，执行前重验身份和源文件摘要，不覆盖、不发原件。支持本人群工作区子目录直属项查询；任意扩展名附件保留原字节，执行仅限获准的原沙箱操作。 | 仍缺完整 Shell、通用文件操作及工具范围。 |
| 82 | 群 · 定时 | 管理员可在一条任务中同时确认固定搜索词、公开网页、群资料和公告；原调度器校验指令摘要、逐项权限与完成回执，逐项至多一次，缺结果不发送。可只改标题、说明或次数而保留原标准化规则；必须重确认授权，唤醒重验管理员及联网策略，支持 `web_search_info`。 | 仍限明确绑定的群只读查询、每个联网工具一个固定目标和获准文件操作，未覆盖原唤醒回合所有可用工具。 |

## 本轮联合证据

从 `04705ce` 到 `e480ccc`，35 个 Python 文件。第 49 行补齐原 Agent 自主心动，**按本人和已核验群的授权范围计 6 行通过、20 行部分兼容**。仅核验成员本人的信息，不把其他成员榜单、跨 Bot 数据或未授权历史包含在通过项内。#197 和 M10 仍开放。

- 入口示例：`群=-123,-456 帮我签到`；`/查我的记忆 私聊和绑定群 群=-123,-456 关键词`；`/预览忘记 私聊和绑定群 群=-123,-456 关键词`。原权限按群核验，不明选多群时不会自行扩展。
- 群图文：`本群分条回复：[提及我]第一句|||第二句[原图]` 仅可引用本人的原图。`TELEGRAM_GROUP_AGENT_MEDIA_REPLY=1` 是原媒体额外开关。`识图并收藏表情 自动命名` 还需 `TELEGRAM_GROUP_AGENT_STICKER_VISION=1`、原策略与视觉能力；只送这一张，待审不参与发送，按 `审核通过我的表情 <审核码>` 复核。原 QQ 全局库不写入。注册回合实测原图、骰子、本人提及、伪造和回执不符；语音、视频、动图及已批准表情尾段没有独立传输用例，不能据此验收全部消息段。
- 委派：`后台用工具[web_search,web_fetch,toolbox] 对照：{"query":"发布说明","target":"https://example.org/releases"}`，同样的工具名适用于项目成员和私聊 `到点委派`。群定时 `用[get_group_info,list_group_notices,web_search,web_fetch] {"goal":"核对读书安排","query":"公开安排","target":"https://example.org/reading"}` 只允许两个原定联网参数；模型每轮至多两次工具调用。以上地址仅作语法示例，不进行实际访问。
- 文件：`/群电脑 新建目录 sandbox:out/资料` 或 `/群电脑 复制 sandbox:inbox/原件 -> sandbox:out/资料/副本`，本人引用预览发送 `/群电脑 确认`。目录创建、嵌套任意后缀文件、权限撤回、冒名与重复确认有合成验证。不是群共享盘。

首轮离线 612 项，607 通过、4 失败、1 跳过（254.87 秒）。修正组合授权的旧错误提示、消除测试对样例次序的依赖。六项定点复核 4 通过、2 失败：1 像素合成图被原最小边策略拒绝；新加的群组合样例一轮发了 3 个调用。保留默认小图拒绝断言，另设测试专用阈值验证待审及批准；改为每轮两个调用后两项复验通过，未修改生产阈值。多群签到扩展后原单群和多群入口 2 项通过。**按最终结果去重为 612 通过、1 跳过**（可选 TGS 渲染缺 rlottie/ffmpeg）。矩阵更新后另复核 10 项文档契约，全部通过，不重复计数。Ruff、Pyright 和 `git diff --check` 通过。使用合成事件、临时数据库、模拟视觉与联网服务。复现时复用第二轮下方禁网脚本，将第一行换为：

```bash
python - tests/test_{affinity_projection,affinity_agent_bridge,agent_memory,memory_link,platform_parity_matrix,agent_sticker,sticker_ai_label,private_tool_catalog}.py tests/test_telegram_{private_affinity_actions,private_affinity_turn,private_personal_tools,private_text_pilot,group_reply_parts,group_agent_dialogue,group_media_computer_ports,group_sticker_owner,sticker_choices,private_sticker_intake,sticker_owner_turn,group_file_catalog,private_file_organizer,private_background_tasks,private_reminder_delivery,worker_directory,scheduled_directory,group_agent_schedule,group_schedule_wake,private_relay,memory_lifecycle,group_profile_tools,group_scoped_memory}.py <<'PY'
```

## 第三轮本地证据

基线 `15e910d`。本轮第 49、50、70 行有增量，但对照 [QQ 私聊定义](../src/plugins/yawn_core/yawn_agent/private/tools.py) 与 [群内定义](../src/plugins/yawn_core/yawn_agent/tools/registry.py)，仍分别缺自主判断、旧私聊及多群检索、跨群统一遗忘。**整行仍为 5 通过、21 部分兼容**。未放开历史批量收集、其他成员或其他 Bot 的资料。

好感：SQLite 同一事务保存虚拟积分改动和待同步记录，文件按原值及目标值摘要核对后写入。实测提交前失败回滚、提交回执丢失、重开数据库后恢复、已落盘不重放、其他 Bot 拒绝和外部改写保留待处理。恢复需要原身份授权，不保证损坏文件自动修复。

迁移：临时 SQLite 按 `d1824f96ab33` 的用户表构造同号 QQ 与 TG 用户和级联子记录，升级至 [f19483a0d2fc](../data/nonebot_plugin_orm/migrations/yawn_core/f19483a0d2fc_affinity_projection.py) 后旧行的新列为 NULL。待同步时拒绝降级。双连接实测旧检查与删列之间会漏掉刚提交的写入；改为先取得 SQLite 写锁再检查，竞争写入被拒。清空合成待办后回退，用户、唯一约束和子记录不变。没有操作真实数据库。

14 个测试文件断网联合回归 **136 通过、0 跳过**（102.44 秒）；17 个变更 Python 文件 Ruff 和 Pyright 通过，差异检查通过。未将重复用例与前轮累加。复现时沿用下方第二轮禁网启动脚本，将其第一行替换为：

```bash
python - tests/test_{affinity_projection,affinity_agent_bridge,agent_memory,memory_link,platform_parity_matrix}.py tests/test_telegram_{memory_lifecycle,private_relay,private_personal_tools,private_text_pilot,private_affinity_*,group_profile_tools,group_scoped_memory,group_affinity_rewards}.py <<'PY'
```

## 第二轮本地证据

基线 `ea171de`。原 23 行部分兼容降为 21 行。第 23 行在模拟提供方下验证选章及全书、仅本人私收和目录变更拒绝；第 52 行只对本人明确授权的单图调用原 `label_image`（模拟识图服务），不把该授权用于第 74 行的群聊识图。

第二轮时第 49 行存在双写风险（已在第三轮替换该发布流程）：`staged_record` 在 `publish()` 后退出时只重置上下文，不回滚已替换的文件。若后续数据库提交失败，个人库存、确认水位与积分可能不一致；仅报告未能核实，不自动重试。

下列 28 个文件断网联合回归：326 通过、1 跳过（可选 TGS 渲染依赖不全）。随后补齐官方引用后，6 个番茄文件定点复验 62/62（59 重合、3 新增）。本轮去重 **329 通过、1 跳过**，不与第一轮累加。31 个变动的 Python 文件通过 Ruff 和 Pyright（0 错误、0 警告）；差异检查通过。

```bash
python - tests/test_telegram_{fanqie_*,sticker_choices,sticker_owner_turn,private_sticker*,private_auto_sticker,group_sticker_owner,private_text_pilot,private_personal_tools,private_read_views,private_affinity_*,web_login,group_affinity_rewards,group_gifts,group_media_computer_ports}.py tests/test_{platform_parity_matrix,fanqie_regressions,fanqie_delivery,agent_sticker,sticker_ai_label,affinity_agent_bridge,private_tool_catalog}.py <<'PY'
import os, sys
def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        raise AssertionError("offline test: network access forbidden")
sys.addaudithook(offline)
for key in ("http_proxy", "https_proxy", "all_proxy"):
    for variant in (key, key.upper()):
        os.environ.pop(variant, None)
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"
import pytest
sys.exit(pytest.main(["-q","-rsf","--disable-warnings",*sys.argv[1:]]))
PY
ruff check $(git diff --name-only ea171de -- "*.py")
pyright --pythonpath "$(which python)" $(git diff --name-only ea171de -- "*.py")
git diff --check ea171de
```

定点复验沿用上述断网入口，仅将文件列表换为 `tests/test_telegram_fanqie_*.py tests/test_fanqie_{delivery,regressions}.py`。

## 第一轮本地证据

合成事件、隔离临时库、模拟服务与原 QQ 路由；逐条测试文件链接见[矩阵](platform-parity.md)。未为补齐字段扩大授权，也未把未确认的平台差异计为通过。

矩阵更新后文档检查 10/10 通过，不重复计数。联合回归选取 70 个测试文件，首轮 1,168 通过、5 失败、1 跳过（389.55 秒）。5 个番茄模拟测试因 HTTPX 从环境读取 SOCKS 代理而缺少 socksio，在禁止网络并隔离代理的子进程中复验 5/5 通过。合计按用例去重：1,173 通过、0 遗留失败、1 跳过（可选 TGS 渲染依赖不全）。79 个变动的 Python 文件通过 Ruff 和 Pyright（0 错误、0 警告），差异检查通过。下列命令在项目 Python 3.10 环境、仓库根目录的 Bash 中运行：

```bash
python -m pytest -q -rs --disable-warnings tests/test_platform_parity_{agent_privacy,matrix}.py tests/test_telegram_{checkin,group_*,configured_tool_contract,sticker_owner_turn,fanqie_*,private_affinity_turn,private_personal_tools,private_text_pilot,private_tool_filter,private_web_search,private_read_views,private_background_tasks,private_relay,private_file_organizer,private_computer_execution,private_auto_sticker,private_sticker*,private_profile,private_reminder_*,scheduled_directory,worker_directory}.py tests/test_{agent_bridge,agent_memory,agent_schedule,agent_sticker,agent_web_search,affinity_*,group_manage*,private_agent,private_computer_kits,private_tool_catalog,fanqie_delivery,fanqie_regressions,scoped_private_sticker_search,sticker_v3}.py
ruff check $(git diff --name-only 294f41d -- '*.py')
pyright --pythonpath "$(which python)" $(git diff --name-only 294f41d -- '*.py')
git diff --check 294f41d
```

仅复验番茄模拟用例时，在子进程内禁止网络连接和域名解析，并隔离 HTTPX 的环境代理配置。没有安装依赖、修改运行配置或调用真实服务。

```bash
python - <<'PY'
import os, sys, pytest
def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        raise AssertionError("offline test: network access forbidden")
sys.addaudithook(offline)
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"
sys.exit(pytest.main(["-q", "--disable-warnings", "tests/test_fanqie_regressions.py",
    "-k", "provider_translates_browser_failure or search_uses_browser_payload_and_order or search_decodes_pua_with_font_from_browser_page"]))
PY
```
