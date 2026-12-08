# QQ / Telegram 对等矩阵

**QQ 功能不缩减。** QQ 是行为基线。Telegram 接入既有 Agent、提示词、工具和业务服务；不为对等裁剪 QQ。「已接受差异」仅适用于 Telegram 一侧。本页是[路线图 #152][roadmap]的对等矩阵。

**本轮核验基线：[95d73ee][baseline]（含 #384），加上本次提醒查询与验收门禁改动。** ✅ 表示所列场景已对等，🟡 表示仅有部分能力或证据，❌ 表示所列入口未接通，⛔ 是平台硬限制，⏸ 为不纳入。测试使用合成事件和隔离数据，不代表已部署或经真实账号验证。**命令和模型工具是两个入口**：群里输入签到能成功，不等于群 Agent 已能替用户调用签到工具。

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
| 番茄小说 | 原队列、下载命令和投递 | 🟡 已有个人收件的原队列复用证据，不由此推断群接收或整套 Agent 生效 | [原队列只发到绑定的 Telegram 用户](../tests/test_telegram_fanqie_queue.py) |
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
| 个人助理 | `notes`、`todos`、`mood`、`chat_prefs` | 🟡 [待办工具](../tests/test_telegram_private_shared_todo.py)可新增本轮明确指定的标题；[明确的私聊文字](../tests/test_telegram_private_agenda_dispatch.py)可查看、按编号完成或恢复待办，由原整理器处理，不把列表交给模型；其余操作未对等 |
| 表情 | `stickers` | 🟡 [只搜本人获准素材](../tests/test_telegram_private_sticker_search_turn.py)，该工具查询不发送 |
| 定时 | `reminders`、`schedules`、`countdowns` | 🟡 [日程只预览](../tests/test_telegram_private_schedule_preview_turn.py)、[提醒查询](../tests/test_telegram_private_read_views.py)；一次性提醒另有命令；本人明确说「查看我的私聊提醒」时，模型可用原提醒列表读取本 Bot 的待发标题和时间，不读提醒正文、不写记录 |
| 联网 | `web_search`、`web_fetch` | 🟡 [授权、配额及撤销](../tests/test_telegram_private_web_search.py)有覆盖，未认定两端所有配置组合对等 |
| 虚拟电脑 | `run_code`、`computer_files`、`computer_kits`、`computer_do`、`toolbox` | 🟡 [原 runner 的离线执行](../tests/test_telegram_private_computer_execution.py)、本人工作区目录/状态和工具箱子集；不复制 QQ 工作区或权限 |
| 后台任务 | `delegate_task`、`delegate_project`、`tasks` | 🟡 当前 Bot 私聊支持本人确认后计算日期间隔，或通过原 QQ worker 只总结本人本条消息提供的文字，本人确认后还可后台整理本条原文：按原 QQ 项目调度先提取要点，再整理提纲；也可用「后台项目：提取要点 → 整理提纲 → 列待办」换行附原文，自选 2–3 个固定的文字处理步骤，确认前可看步骤，运行中可查进度，完成后可看各步成果。可查看结果、列举或取消本人的任务；不开放文件、联网工具、自定义成员或任意工作流，仍未完全对等。[注册入口、重绑定及撤权](../tests/test_telegram_private_background_tasks.py)、[登记][parity] |
| 群与桥接 | `group_recent`、`group_bridge`、`group_manage` | 🟡 私聊模型只提供向绑定群的转告和代改名预览，必须原人引用同 Bot 的预览确认；群最近会话未因此开放。[桥接回归](../tests/test_telegram_private_relay.py) |
| 账号与设置 | `my_persona`、`webui_account`、`offers`、`my_data`、`list_commands`、`feedback`、`bot_status` | 🟡 命令工具只列当前私聊可用命令；本人可读取已录入的私聊人设、数据计数与提议配置/统计，Telegram 管理员只可获经白名单裁剪的运行状态。不是账号管理或明文导出。[授权视图](../tests/test_telegram_private_read_views.py)、[私聊契约](../tests/test_telegram_private_personal_tools.py) |

## 群 Agent：76 个工具

QQ 名称来自[原群工具注册表](../src/plugins/yawn_core/yawn_agent/tool_registry.py)。[Telegram 群绑定](../src/plugins/yawn_core/yawn_agent/telegram_group_capabilities.py)在原 QQ 注册表的名称、参数和工具回合不变的前提下，只投影当前 Bot、群、操作人实际获准的操作。❌ 表示这里缺少模型入口，不代表同类命令完全不可用。

| 功能族 | QQ 目录 | Telegram 群模型入口 |
|---|---|---|
| 群资料 | `get_group_info`、`get_group_honor`、`set_group_name` | 🟡 能查本群名称、人数；改名须群管核对并确认预览；群荣誉按上表不做。[只读契约](../tests/test_telegram_group_agent_read_tools.py)、[群管测试](../tests/test_telegram_group_manage.py) |
| 成员 | `get_group_member`、`find_group_member`、`list_group_admins`、`list_group_members`、`set_group_card`、`set_special_title` | 🟡 可按 ID 查本群获准成员；本人明确询问时，由原工具列出本群非匿名、已授权的管理成员。普通成员枚举、搜索和模型设置头衔仍未接齐。[注册入口与匿名隔离](../tests/test_telegram_group_agent_read_tools.py)、[登记][group] |
| 历史 | `get_message`、`get_recent_group_messages` | ✅ 原工具可查当前 Bot 此群的近期文字和其中单条消息；不返回退出、其它 Bot 或非文字来源。[历史契约](../tests/test_telegram_group_agent_read_tools.py) |
| 工具发现 | `discover_tools` | ✅ 原目录仅发现当前 Bot、此群和发言人获准的工具。[能力层注册入口](../tests/test_telegram_group_capability_layer.py) |
| 记忆 | `search_group_memory`、`note_our_bond`、`remember_about_me`、`forget_about_me` | 🟡 可搜索本 Bot、本群且成员仍同意的摘要；也可明确记住或删除本人在本 Bot、本群的一条画像，复用原 QQ 校验；不跨群、不写私聊，也不禁止未来从新消息重新提取。其它写入能力仍另验。[历史记忆隔离](../tests/test_telegram_group_scoped_memory.py) |
| 画像与关系 | `get_person_profile`、`list_user_relations`、`record_user_relation`、`get_my_relationship` | 🟡 原画像与关系工具接到当前 Bot 和群：只查本人、本人原生点名或回复的成员；写关系须本人明确要求，Bot 羁绊只返回本人。旧未标记的 Telegram 画像不作依据。[注册入口及兼容升降级](../tests/test_telegram_group_profile_tools.py) |
| 签到与好感 | `checkin_for_me`、`get_my_checkin`、`my_affinity`、`affinity_action`、`affinity_moment` | 🟡 已接本人签到状态、签到及合规好感查询和操作；不开放背包、使用道具及来信，独立回忆工具仍待覆盖。[注册入口](../tests/test_telegram_group_capability_layer.py) |
| 与私聊互通 | `move_to_private`、`add_to_my_assistant`、`my_private_followups` | 🟡 群可把经确认的说明交给发言人本人的同 Bot 私聊；只显式共享本人所选的一条记忆，不批量互读。[群与私聊测试](../tests/test_telegram_private_relay.py) |
| 表情与反应 | `search_reactions`、`save_sticker`、`steal_sticker`、`my_stickers`、`react_to_message` | 🟡 可查本 Bot、本群明确批准的表情；只在发言人明确请求时以原生图片或动图发一条，不可收藏、偷取、跨群或读取私聊素材。[本群隔离契约](../tests/test_telegram_group_media_computer_ports.py) |
| 消息 | `send_message`、`send_forward` | 🟡 可回复群文字；可按明确发言人的请求用原工具发一条批准的表情；通用模型发消息尚未开放。合并转发按上表不做。[群回复](../tests/test_telegram_group_agent_dialogue.py)、[表情发送](../tests/test_telegram_group_media_computer_ports.py) |
| 公告 | `list_group_notices`、`create_group_announcement`、`delete_group_notice` | 🟡 复用群管的权限、限额和审计；本人确认后，原生发布、可选置顶和撤回；只查同一 Bot 发在本群的已核对回执，不查他人置顶或完整历史。[注册入口和撤权](../tests/test_telegram_group_agent_notices.py) |
| 精华 | `list_essence_messages`、`set_essence_message`、`remove_essence_message` | 已接受差异（拍板 2026-12-05）：不做；[登记][roadmap] |
| 群管 | `list_muted_members`、`mute_member`、`unmute_member`、`recall_message`、`recall_bot_message`、`kick_member`、`set_whole_group_mute`、`set_group_admin` | 🟡 原群管权限+当前机器人权限+本人确认；只支持适配的操作，不提供撤回他人任意消息、全群禁言或把普通成员设为管理员。[群管测试](../tests/test_telegram_group_manage.py) |
| 文件 | `list_group_files`、`search_group_files`、`get_group_file_space`、`list_agent_files`、`get_group_file_link`、`create_group_folder`、`delete_group_file`、`move_group_file`、`rename_group_file`、`delete_group_folder`、`send_file` | 🟡 用文档消息替代群文件：只经本人确认转送其原始文档，超限明示；不开放 QQ 文件库。[转告与文档测试](../tests/test_telegram_private_relay.py) |
| 虚拟电脑 | `run_python`、`run_shell`、`list_sandbox_files`、`read_sandbox_file`、`delete_sandbox_file`、`sandbox_info`、`import_attachments`、`list_chat_attachments`、`import_group_file` | 🟡 复用 QQ 文件工具，只查看当前 Bot、群、发言人的隔离产物；本人明确指定文件时可删除，也可列本人本条原始群消息的附件元数据；附一份 TXT/CSV 并 @ 本 Bot 写「文件入箱」可存入本人隔离收件箱（不覆盖、不把内容交给模型）；不读取历史，转发不能授权；不开放群 shell、联网、运行代码或任意路径。[本群隔离契约](../tests/test_telegram_group_media_computer_ports.py) |
| 联网 | `web_search`、`web_fetch`、`web_search_info` | 🟡 复用原检索工具；查询必须是发言人明示的词，抓取仅限明示网址或本轮检索条目，保留原策略、公开网址限制及配额。[能力层入口](../tests/test_telegram_group_capability_layer.py) |
| 定时 | `schedule_task`、`list_scheduled_tasks`、`update_scheduled_task`、`cancel_scheduled_task` | 🟡 复用原规则和群提醒：模型只能提议，真人回复本群原预览后才能增删改停；支持单次、按日周月及 cron，不等于定时搭载 Agent 或私聊提醒。[端到端提醒契约](../tests/test_telegram_group_agent_schedule.py) |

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

[baseline]: https://github.com/Wohaokunr/yawn_bot/commit/95d73ee48540b5b83943b3706aeddca4a543b5ef
[historical-baseline]: https://github.com/Wohaokunr/yawn_bot/commit/a168b23fbbdb086e50bb2e52d05d143b8886fcf0
[roadmap]: https://github.com/Wohaokunr/yawn_bot/issues/152
[group]: https://github.com/Wohaokunr/yawn_bot/issues/188
[bridge]: https://github.com/Wohaokunr/yawn_bot/issues/193
[config]: https://github.com/Wohaokunr/yawn_bot/issues/195
[parity]: https://github.com/Wohaokunr/yawn_bot/issues/197
