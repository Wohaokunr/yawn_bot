# yawn_agent — 群聊与私聊 Agent

QQ、Telegram 共用对话、工具、发言和调度能力。由父插件的 `_load_sub_plugins()` 动态加载。
平台接入、投递和授权边界见 [README.md](README.md)。

**本目录的硬约束写在 [AGENTS.md](AGENTS.md)，下方已导入；改代码前必须遵守。**
根目录 [AGENTS.md](../../../../AGENTS.md) 中关于 RPG 的约束不适用于这里。

@AGENTS.md

## QQ 群聊一轮对话的数据流

1. `adapters/qq/agent.py` 监听群消息 → `adapters/qq/message_parser.py` 归一化（含嵌套引用、转发摘要）→ 落库 `GroupAgentMessage` → 判定是否触发（不 @ 的隐式触发见 `group/implicit_trigger.py`）。
2. `group/turn_intake.py` 回合整形（只喊一声等待补充、同成员连发合批）→ `group/collector.py` 有界队列。
3. `group/dialogue.py` 编排：`context/loader.py` / `context/repository.py` 取数据 → `context/history.py` 稀疏化与相关性筛选 → `context/budget.py` 装箱 → `prompts/group.py` 拼提示词（`prompts/persona.py` 编译人设）。
4. `tools/planner.py`（无上下文轻量模型）判断要哪些工具包，`tools/preload.py` 按发现权限预装 → `tools/router.py` 定核心包/轮次/消息段 → 调 `../llm.py`（`group/turn_budget.py` 定超时与轮次）→ `tools/executor.py` + `tools/handlers/` 执行（`tools/registry.py` 声明 schema 与权限级别）；慢回合反馈在 `runtime/progress_notice.py`。
5. `speech/plan.py` 生成并质检 `SpeechPlan` → `speech/rhythm.py` 规划分条与停顿 → `adapters/qq/outbound.py` 逐条校验 → `adapters/qq/delivery.py` 用 `speech/delivery.py` 按节奏发送 → `speech/finalize.py` 推进状态。
6. 全程 `runtime/execution_trace.py` 记录有界、脱敏的诊断轨迹，`prompts/capture.py` 附上每次真实发给模型的完整请求，供 WebUI 调试页使用。

主动发言走 `group/proactive.py`（调度/副作用）+ `group/proactive_policy.py`（决策）；冷场暖场门槛在 `group/idle_warmup.py`；短会话在 `group/conversation.py`。

## 模块分组

| 分组 | 文件 |
|---|---|
| 平台注册 | `adapters/registry.py`、`adapters/qq/integration.py`、`adapters/telegram/integration.py` |
| Telegram | `adapters/telegram/group/`、`adapters/telegram/private/`、`adapters/telegram/file_grants.py` |
| 入口与配置 | `__init__.py`、`adapters/qq/agent.py`、`runtime/config_store.py`、`command_definitions.py`、`adapters/qq/commands.py`（群内配置/记忆命令）、`runtime/log.py` |
| 入站与回合 | `adapters/qq/message_parser.py`、`group/implicit_trigger.py`（叫名字/接着提需求）、`group/turn_intake.py`、`group/collector.py`、`group/turn_taking.py`、`group/turn_fallbacks.py`、`group/turn_budget.py`（超时/轮次/时限）、`runtime/llm_retry.py`（模型没回应时要不要再试：按失败原因判断，群聊/私聊/小助手共用）、`group/turn_completion.py`（群聊请求模型的包装：抖动重试、轮次/时限用完时的收尾轮）、`runtime/progress_notice.py`（贴表情与进度提示）、`group/activity.py` |
| 对话编排 | `group/dialogue.py`、`group/dialogue_support.py`、`group/turn_support.py`、`group/runtime_support.py` |
| 上下文 | `context/models.py`、`context/loader.py`、`context/repository.py`、`context/history.py`、`context/budget.py`、`context/topic_state.py`、`speech/emotion.py` |
| 提示词与人设 | `prompts/group.py`、`prompts/sections.py`（全部提示词分段登记、WebUI 覆盖存储与解析、位置清单；作用域 global / 群号 / `user:<QQ>`，后者只收 `private.*` 与 `ptool.*`，私聊回合用 `use_private_user` 绑定当前用户与链路）、`prompts/persona.py`（PersonaCard、模板、解析/编译/行为推导）、`prompts/persona_library.py`（人设库与全局人设缓存）、`stickers/reactions.py` |
| 审计 | `runtime/audit_outcome.py`（审计 result → 成功/跳过/失败/待确认） |
| 工具 | `tools/registry.py`（schema/权限/白名单别名）、`tools/router.py`（核心包/发现打分/消息段/轮次）、`tools/planner.py`（工具路由模型）、`tools/preload.py`（按路由预装）、`tools/executor.py`（执行与二次校验）、`tools/args.py`（参数校验、错误分类、回合账本）、`tools/execution.py`、`tools/support.py`、`tools/result_speech.py`、`tools/handlers/`（按族：`admin`、`checkin`、`files`、`history`、`inbox`、`member`、`memory`、`message`、`notice`、`sandbox`、`web`、`schedule`） |
| 代码沙箱 | `sandbox/client.py`（runner HTTP-over-Unix-socket 客户端、15 秒健康缓存）、`sandbox/policy.py`（开放范围/仅管理员/冷却/每日次数，JSON 落在 `data/agent_sandbox/`）、`sandbox/refs.py`（`sandbox:<路径>` 引用取回与清理）、`sandbox/output.py`（报错摘要、traceback 精简、按行截断）、`sandbox/inbox.py`（群聊附件入箱：收集本条/引用/历史附件、取字节链路、内容哈希命名、每轮自动放入）、`sandbox/inbox_store.py`（入箱事件 JSONL、隐私抹除）、`tools/handlers/inbox.py`（`import_attachments` 等三个工具）；runner 本体在仓库根 [sandbox/](../../../../sandbox/README.md) |
| 网页搜索 | `web_search/client.py`（DeepSeek Search/Fetch API 客户端：密钥来源、重试、错误分类、网址安全校验）、`web_search/policy.py`（开放范围/限额/每日用量/最近调用，JSON 落在 `data/agent_web_search/`）、`web_search/output.py`（查询运算符拼装、TTL 缓存、结果与正文投影）、`tools/handlers/web.py`（`web_search`/`web_fetch`/`web_search_info`）；WebUI 后端 `../webui/web_search.py`、前端 `webui/src/web-search/` |
| 表情包 | `stickers/library.py`（库与 `index.json`，sha256 去重、按群开放、待审核）、`stickers/policy.py`（开关/频率/冷却/每日上限/收藏策略/用量，JSON 落在 `data/agent_stickers/`）、`stickers/markup.py`（`[表情:名字]` 标记 ↔ `sticker` 伪段、菜单提示词，纯函数）、`stickers/send.py`（发送前解析与门控、本轮菜单）、`stickers/reactions.py`（旧 reaction_id 接口）、`stickers/labeler.py`（识图模型 AI 标注：起名/标签/什么时候发/图上的字/是否适合、宽容解析、进程内缓存、`merge_label` 三种写回模式）、`stickers/intake.py`（上传/收藏/偷图共用的入库：去重、缺名缺标签时 AI 补、不合适转待审核）、`stickers/label_jobs.py`（WebUI 批量重标任务：进程内、后台车道、可取消、每张留撤销快照）、`tools/handlers/sticker.py`（`save_sticker`、`steal_sticker`）、`tools/handlers/sticker.py` 里还有成员自助的 `my_stickers`、`private/sticker_tool.py`（私聊工具 `stickers`：steal/search/mine/stats/rename/remove/protect/unprotect，记住他 10 分钟内发的图）、`stickers/self_service.py`（群聊与私聊共用的成员自助规则）、`stickers/meta.py`（只读文件头取宽高/帧数）、`stickers/health.py`（库体检与一键修复）、`stickers/insights.py`（用量统计、趋势、没对上的名字）、`stickers/archive.py`（zip 导出/导入）；库 3.0 另有别名、置顶、权重、合集、回收站、拉黑、按群单独设置；WebUI 后端 `../webui/stickers.py`、前端 `webui/src/stickers/` |
| 定时任务 | `schedule/spec.py`（纯规则引擎：单次/间隔/每天/每周/每月/cron、窗口、起止、跳过日期、描述与预览）、`schedule/policy.py`（开放范围/谁能建/数量与频率/免打扰/补跑/重试策略，JSON 落在 `data/agent_schedule/`）、`schedule/store.py`（校验、限额、去重、租约领取、暂停/恢复/取消）、`schedule/runner.py`（20 秒调度、到点唤醒 Agent 或直接提醒、重试与自动暂停）、`schedule/wake.py`（唤醒回合的 contextvar 与提示词载荷，`set_via` 标来源）、`tools/handlers/schedule.py`（四个工具，`deliver_to="private"` 设私聊提醒、`ref="p…"` 改删本群来源的私聊提醒）；打通私聊：`private/schedule.py`（私聊提醒纯函数：规则、到点收集、重试、暂停/顺延、视图）、`schedule/hub.py`（g/p 统一引用、他名下全部定时事项、给群建任务的权限与待确认、自动暂停私聊告知）、`private/schedule_tool.py`（私聊工具 `schedules`）、`private/proactive/turns.py`（到点替他去办的私聊回合） |
| 发言 | `speech/format.py`（QQ 纯文本清洗）、`speech/claims.py`（完成声明核验）、`speech/plan.py`、`speech/act.py`、`speech/policy.py`、`speech/native.py`、`speech/quality.py`、`speech/scorecard.py`、`speech/runtime.py`、`speech/finalize.py`、`speech/rhythm.py`（发言节奏：三竖线分条、整段/分条/连发/蹦字、打字停顿）、`speech/delivery.py`（按节奏依次发送、催促合并、失败停止、逐条落库） |
| 发送与能力 | `adapters/qq/outbound.py`（唯一发送通道）、`adapters/qq/capabilities.py`（OneBot 能力矩阵与机器人权限）、`media/safe_download.py`（出站下载白名单与重定向校验） |
| 主动与短会话 | `group/proactive.py`、`group/proactive_policy.py`、`group/idle_warmup.py`（冷场暖场门槛/退避/骰子）、`group/conversation.py` |
| 签到与好感 | `group/member_standing.py`（发言人层的好感等级/连签投影、群聊互动加好感 `reward_group_interaction`）、`tools/handlers/checkin.py`（`checkin_for_me`/`get_my_checkin`）、`tools/handlers/affinity.py`（`my_affinity`/`affinity_action`/`affinity_moment`，只作用于调用者本人，私聊工具 `affinity` 共用同一套 payload）；业务逻辑在父插件 `../checkin_service.py`、`../affinity.py`、`../affinity_perks.py`、`../affinity_economy.py`。好感等级会抬各额度（私聊轮数/联网/表情、群里网页搜索/沙箱/收表情、改人设、列表记忆条数）：额度检查点统一走 `affinity_perks.bonus_limit`；主动提议要到「面熟」，提议间隔按等级的主动程度缩放（`offer_interval_factor`，他自己设过间隔时不缩放）；后台小助手每日件数按 `private_task_bonus` 加成。羁绊视图（称号/说话方式/主动程度 + 本轮的纪念日/连续来往/心情等）在群聊进 `bot_bonds`，规则段 `core.affinity_guidance` 只在有这些字段时追加；私聊长期层 `relationship`、本轮层 `relationship_today` |
| 私聊 Agent | `private/agent.py`（一轮编排：日上限、上下文、按“越稳定越靠前”分层拼请求、工具循环、重试与防复读、完成声明核验、分条发送、私聊好感与记忆整理）、`private/cache.py`（前缀缓存：锚定历史窗口、分层指纹、命中统计）、`private/context.py`（只读上下文，分长期/本轮两层：共同群、好感等级、签到、群里关系与画像、共同认识的人、各群近况、他最近在群里说的话、对话回顾，每层字符预算）、`private/tools.py`（35 个私聊工具（含表情包 `stickers`）（旧名经 `LEGACY_ALIASES` 仍可调），含 `my_status` 状态查询、`recall` 回想、`memory_link` 记忆打通设置的表与分发，都只作用于本人；`group_manage` 群管代办只给群主/管理员；`bot_status` 只给超级管理员；`my_persona` 改本人的私聊人设；工具描述经 `ptool.<名字>` 分段可按全局/本人覆盖）、`private/tool_catalog.py`（工具渐进式披露：10 个工具族目录、直达工具、`open_tools` 紧凑签名、`use_tool` 拆包、披露用量统计）、`private/persona.py`（每用户私聊人设：存个人数据 `persona` 键，生效顺序 本人专属卡 → 本人选的人设库模板 → 策略里的私聊默认 → 群聊全局 → 内置；策略 `persona_policy.json`、自助次数/字段/锁定、历史与撤销、定时问候口吻、表情包额度收窄）、`private/prompt_registry.py`（私聊提示词注册表：分组、8 条链路（主回合/汇报/群里转私聊/到点代办/主动提议/协调/小助手/记忆整理）、目录、体检、提升为全局、按草稿预览完整请求）、`private/organizer.py`（笔记/待办/提醒/倒数日/心情/聊天偏好 + 提示词摘要）、`private/services.py`（好感明细、签到榜、备用小工具箱分发、聊天统计、我的数据、反馈、私聊联网搜索、管理员状态）、`private/toolbox.py`（计算/换算/日期/骰子/运势/世界时间，纯函数；只在虚拟电脑用不了时作备用）、`private/store.py`（个人数据 JSON，每人一个文件，无迁移）、`private/proactive/scheduler.py`（20 秒一次：到点提醒（含重试、agent 模式唤醒）、早安、签到提醒、生日、倒数日）、`private/proactive/`（主动提议的 16 类候选、冷却与静音、打扰控制门槛、【提议:n】标记、投递和回复反馈、`offers` 工具）、`private/proactive/policy.py`（主动提议全站策略与当日用量 JSON，`data/private_agent/offers/`）、`private/proactive/offers.py`（每 60 秒的提议调度、只读工具的提议回合、WebUI 预览/现在试一次）、`private/memory.py`（私聊记忆 `scope="private"`）、`private/prompt.py`（提示词文本，登记在 `prompts/sections.py` 的 `private.*`）、`private/delivery.py`（回复分条 + 表情包/图片/文件发送、私聊表情包额度）、`private/computer.py`（每人一个虚拟电脑工作区 `p<QQ>`：run_code/computer_files/computer_kits/computer_do、联网状态、发送前取文件、私聊附件入箱）、`sandbox/computer_kits.py`（能力包目录：13 包 167 个能力的说明与参数 DSL，对应 `sandbox/yawnkit/caps`）、`private/turn_taking.py`（发言判断：不回/等他说完/让给下一轮）、`private/team.py`（团队留言板：主智能体与小助手、小助手之间互发消息，协调回合）、`private/tasks.py`（后台小助手任务与多成员项目：并发槽、日上限、依赖接力、进度、汇报、追问、取消、重启恢复）、`private/worker.py`（子智能体循环：只看任务单，web/computer（电脑用不了时才是 toolbox）+ plan/memo/team + finish/ask_user/report_progress，上下文压缩与续跑；任务单带聊天节选与人设短卡）、`private/voice.py`（对外只有一个“我”：清内部词、人设短卡、聊天节选、自然进度、重活工具名单与自动转后台的素材，纯函数）、`group/group_manage.py`（群管代办：私聊工具 `group_manage` 与 WebUI 群管理共用，双重实时校验、处置边界、私聊“等他下一句再确认”、每日额度、每群策略与操作记录 JSON `data/group_manage/<群号>.json`、群待办 NapCat 扩展接口）；`group/agent_bridge.py`（群聊 ↔ 私聊协作：群里转私聊、私聊替他在群里转告/提问并收回复、群里给私聊小助手记事；隐私边界、待确认、额度、回复索引）、`private/bridge_tool.py`（私聊工具 `group_bridge`）、`private/proactive/turns.py`（群里转私聊的开场回合）、`tools/handlers/bridge.py`（群聊工具族 `private`）；入口在父插件 `../private_chat_bridge.py` |
| 记忆 | `memory/compaction.py`（整理、排序、治理）、`memory/hygiene.py`（脱敏/注入/敏感类别/近似去重）、`memory/retrieval.py`（工具检索）、`memory/access.py`（召回计数缓冲）、`memory/consolidation.py`（周摘要）、`memory/self_service.py`（成员自助记住/忘掉）、`memory/link.py`（群聊记忆 ↔ 私聊记忆打通：本人定的流动规则、忘掉的墓碑、私聊 → 群按类别共享、流动记录、WebUI 视图；数据在私聊个人数据 `memory_link` 键）、`memory/bot_bond.py`（Bot 自己和成员的关系：互动统计、有界推导、注入视图、工具与治理） |
| 媒体 | `media/inputs.py`、`media/fetch.py`（识图取字节链路、失败原因码、取图统计）、`media/context.py`、`media/provider.py`、`media/store.py`、`media/caption.py`、`media/memory.py`（看过的图的短期转述，给历史用）、`group/turn_media.py`（一轮的图片装载、多模态能力记忆、收图即转述） |
| 诊断 | `runtime/execution_trace.py`、`prompts/capture.py`（每次真实模型请求的完整快照，挂在 Trace 上，脱敏有界；私聊请求按用户进各自的环形缓冲，每人 8 次、最多 64 人，带链路与人设来源） |
| 本地测试 | `tests/test_context_and_parser.py`（大部分 Agent 测试在仓库根 `tests/test_agent_*.py`） |

## 关联位置（跨目录）

- **数据表**：Agent 的模型不在本目录，而在 [../data_models/](../data_models/CLAUDE.md)（`group_agent_config`、`group_agent_message`、`agent_memory`、`agent_audit`、`agent_media_*`、`agent_persona_template`）。改表要走迁移，见 [data/CLAUDE.md](../../../../data/CLAUDE.md)。
- **LLM 客户端**：[../llm.py](../CLAUDE.md)（模型路由、并发上限）。
- **WebUI**：后端 [../webui/agent*.py](../webui/CLAUDE.md)；前端 [webui/src/agent-*](../../../../webui/CLAUDE.md)（cockpit、配置面板、调试轨迹）。
- **测试**：[tests/test_agent_*.py](../../../../tests/CLAUDE.md)、`tests/test_group_agent.py`；各改动该跑哪些见 AGENTS.md「质量门槛」。
- **代码沙箱**：runner 与镜像依赖在 [sandbox/](../../../../sandbox/README.md)，WebUI 管理页后端 `../webui/sandbox.py`、前端 `webui/src/sandbox/`。
- **定时任务**：数据表 `../data_models/agent_scheduled_task.py`，WebUI 管理页后端 `../webui/schedules.py`（含 `/schedules/private*` 私聊提醒）、个人页后端 `../webui/me_schedule_routes.py`、前端 `webui/src/schedules/` 与 `webui/src/me/MySchedulesPage.tsx`，测试 `tests/test_agent_schedule.py`、`tests/test_webui_schedules.py`、`tests/test_schedule_bridge.py`。
- **设计文档**：[docs/agent-speech-*.md](../../../../docs/CLAUDE.md)；配置项见 [docs/configuration/ai-agent.md](../../../../docs/configuration/ai-agent.md)。
