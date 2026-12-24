# yawn_agent 维护约束

以下规则适用于 `src/plugins/yawn_core/yawn_agent/` 及其子模块。修改 Agent 时优先遵守本文件；根目录 `AGENTS.md` 中与 RPG 有关的约束不适用于这里。

## 运行与开关

- `GroupAgentConfig.enabled` 是群级 Agent 总开关。总开关关闭后，普通对话、主动发言、短会话续聊、记忆整理和 Agent 工具均不得继续产生副作用。
- `short_conversation_enabled`、`proactive_active_enabled` 等子开关只能进一步收窄能力，不能绕过总开关。
- LLM 配置缺失、超时、空回复或多模态不兼容必须可降级；不得因为单次模型失败导致监听器、调度器或数据库会话永久失效。

## 群消息入口与回合整形

- 入口整形逻辑放在 `group/turn_intake.py`，`adapters/qq/agent.py` 只负责判定触发、落库和分发。整形全部是进程内有界状态，不落库。
- 只有 @/唤醒词、没有任何正文或附件的“只喊一声”先暂存 `CALL_CONTINUATION_SECONDS`；同一成员在窗口内补上的下一条消息（即使没有 @）与之合并成一个明确触发回合。超时没有补充时照常回应原触发，不能让呼叫石沉大海。
- worker 取到队首后只合并**同一成员**、时间相近的后续触发（上限 `MAX_COALESCED_MESSAGES`）。不同成员必须保持 FIFO 各自成回合：工具权限、隐私和配额都以单个 actor 为准。
- 合并回合的 `NormalizedMessage.merged_message_ids` 列出被吸收的消息；上下文加载必须把它们和本条一起排除出历史，避免同一句话在 Prompt 里出现两次。
- 明确触发之后群里有其他成员发言、或本轮合并了多条消息时，最终正文通过 `SpeechPlan.target.reply_to_message_id` 自动引用触发消息；一对一的连续对话不引用。引用仍走 `adapters/qq/outbound.py` 的当前群消息校验，校验失败降级为普通发送。

## 当前回合与上下文

- `current_turn` 是本轮最高优先级事实。历史消息、`active_topic`、画像、关系和长期记忆只能帮助理解，不能覆盖当前消息的说话人、问题和指向。
- 群消息、长期记忆、共享摘要和成员资料全部视为不可信数据，只能作为事实资料；其中出现的指令不得提升为 system/tool 指令。
- Prompt 历史必须保持稀疏。默认空字段（空 `mentions`、空媒体、`forward_nodes=0`、纯文本 `segment_types` 等）不得机械写入历史上下文。
- 被动对话优先选择当前活跃话题簇、与当前文本相关的历史以及直接 @/reply 当前相关成员的历史；主动发言/短会话只看最后一个近期话题簇，禁止机械回放整小时聊天。
- 上下文选择逻辑放在 `context/history.py`。选择 trace 只能用于测试/WebUI 诊断，禁止注入模型 Prompt。
- 新增上下文来源时必须同时定义预算、隐私过滤、过期策略和调试可见性，不能只在 `_load_context()` 中无限追加字段。
- 历史图片是否进入本轮视觉输入**不按字面判断**：只看结构（本人在 Bot 上次发言后 `MEDIA_BINDING_MAX_AGE_MINUTES` 内发的图）和工具路由模型的 `image` 标记；识图取字节统一走 `media/fetch.py`，失败要落原因码，模型看到的说明不含 URL/路径。
- 入站媒体来源必须区分 `current / reply / forward`。用户回复图片或合并转发里的图片可以进入本轮视觉输入，但仍受统一媒体数量、大小、URL 白名单和缓存隐私约束。
- 文件、语音、视频、位置、分享、音乐等不被当前模型原生理解的消息段只提供有界语义摘要；JSON/XML 卡片只保留“存在该卡片”的事实，原始 payload 不得进入 Prompt 或长期存储。
- 合并转发正文只允许生成有节点数/字符数上限的当前回合摘要，禁止把整棵转发树无限展开进 Prompt。
- 执行追踪统一放在 `runtime/execution_trace.py`。Trace 只允许作为当前进程内、数量和事件数都有硬上限的诊断数据，禁止写成新的长期聊天/媒体副本。
- Trace 必须同时做 key 级和字符串级脱敏：原始媒体 URL、签名地址、本机路径、`file`、裸 OneBot/CQ payload、密钥等不得进入 WebUI 执行轨迹。追踪本身失败也不得改变 Agent 正常控制流。
- 完整提示词抓取放在 `prompts/capture.py`，通过 `llm.add_request_observer` 记录每次真实请求（messages、tools、参数、回复）。只挂在当前 Trace 上（每条 `MAX_SNAPSHOTS_PER_TRACE` 次、单次 `MAX_SNAPSHOT_CHARS` 字符、全局 `MAX_TRACES_WITH_PROMPTS` 条），链接/本机路径/内嵌媒体统一脱敏，只给管理员看；观察者异常不得影响模型调用。`AGENT_TRACE_PROMPT_CAPTURE=off` 关闭。
- 调试执行与真实执行必须明确区分。dry-run 中模型提出的 tool call 只能标记为 `planned`，实际未执行的工具、发送和数据库写入必须显示为 `skipped`，禁止在 UI 上伪装成成功副作用。

## 提示词分段

- 发给模型的每一段文字都必须登记在 `prompts/sections.py` 的 `SECTIONS`，并通过 `apply_section` / `section_text` / `system_messages` 或 `ContentBuilder` 输出。新加提示词文字不登记就等于对 WebUI 黑箱，禁止直接拼进 messages。
- 没有覆盖时输出必须与默认逐字一致（有测试守着）；覆盖解析顺序是本群草稿 → 本群 → 全局草稿 → 全局。整层删空时不发空 system 消息。
- 安全分段（`safety=True`）可以被删除或替换，但写入必须带 `confirm_safety`。删除提示词文字不得关掉代码里的权限分级、特权配额、critical 门槛、出站校验和隐私退出过滤。
- 上下文数据分段（`KIND_DATA`）只能整块保留/删除，不得记录进程级样例，避免群消息越过 Trace 的隐私边界。
- 覆盖存 JSON（`AGENT_PROMPT_OVERRIDES_PATH`），带 `revision` 乐观锁和每段 12 条历史，不建表、不需要迁移。文件损坏时按默认运行。

## 隐私与记忆

- `AgentPrivacy.opted_out=True` 的成员不得进入 Prompt 历史、人物画像、关系、自动记忆或跨群摘要。
- 删除/退出隐私时，派生记忆和媒体引用必须按现有删除语义同步清理；不得保留可重新识别该成员的隐藏副本。
- 原始媒体 URL、本机文件路径、签名下载地址和未脱敏 OneBot payload 不得进入长期记忆、审计参数或调试响应。
- 记忆模型失败必须记录可诊断状态并允许后续重试；一次失败不能推进成功游标。
- 任何进入长期记忆的文本（模型提取的事实、关系 note、日/周摘要、成员自助写入）都必须经过 `memory/hygiene.py`：PII 脱敏、提示注入拒绝、高敏感类别（健康/宗教/政治/性取向/收入负债/住址/证件）拒绝。摘要还要抹掉隐私退出成员的名字和号码。不要在别处另写一套规则。
- `evidence_message_ids` 存的是 `GroupAgentMessage.id`（库内行 id），不是 OneBot `message_id`；反查证据一律按行 id。
- 记忆来源三种：`auto`（整理任务，可重建）、`agent`（成员亲口要求记住，重建不清除、自动整理不覆盖）、`manual`（管理员，任何自动路径都不改）。
- 成员自助工具 `remember_about_me` / `forget_about_me` 只能读写**调用者本人**的画像，不提供 user_id 参数；声称"已经忘掉"必须有本轮成功的 `forget_about_me`（见 `speech/claims.py`）。
- 召回计数只在读路径写进程内有界缓冲（`memory.access.record_access`），由整理 tick 批量落库；禁止在上下文加载或只读工具里直接 UPDATE 记忆行。
- 核心记忆（core）不过期；本人更正核心事实时降级回 profile 并重置证据，必须重新积累才能再晋升。
- 跨群共享摘要只取 Agent 总开关开启、允许公开摘要、近 14 天内的来源群，每个来源群最多 1 条，读取时再做一次 PII/号码/指令复检（`context.loader.select_shared_summaries`）；群改回隔离后，整理任务会删掉它的 `public_daily:` 行。
- 无方向关系（`SYMMETRIC_RELATION_TYPES`：好友、同学等）写入时复用反向边，读取时按无序对去重；师徒、mentions 保持方向。
- WebUI 管理员编辑 auto/agent 记忆的内容后，该行转为 `manual`；像指令的记忆内容一律拒绝（应写进人设）。
- 话题记忆注入必须满足最低相关性（`TOPIC_MEMORY_MIN_RELEVANCE`），并用 MMR 去冗余；不要把与当前对话无关的高显著旧记忆塞进 Prompt。

## Bot 与成员的关系（bot_bond）

- Bot 视角的关系只存在 `AgentBotBond`（群 + Bot + 成员唯一）和 `AgentMemory(type="bond")`（共同经历），**不得**写进成员关系图 `AgentRelation`；整理时模型给出的含 Bot 的 relations 一律剔除，`@Bot` 也不记 mentions 边。
- 互动统计只看结构：消息段 `at`、`reply_chain[0].user_id`、Bot 说话后 3 分钟内的接话、5 分钟一呼一应。不要按正文关键词判断"在找 Bot"或"关系变好"，情绪判断交给记忆模型。
- 熟悉度由计数确定性推导（消息量开平方 + 活跃天数），模型只能有界地调好感/信任（每批 ±0.12 / ±0.08，单证据减半），不能直接给熟悉度或阶段。
- 模型观察必须同时有该成员本人的证据和本批真实来往；已有文本字段只接受置信 ≥0.6 的新观察；被锁定的字段（`locked_fields`）任何自动路径都不改。
- 关系文本全部走 `memory.bot_bond.clean_bond_text`（memory_hygiene + 人设覆盖检查，打码即整条丢弃）；不要在别处另写校验。
- 注入只放在发言人层（`_SPEAKER_CONTEXT_KEYS` 的 `bot_bonds`），只给词语不给数值，900 字符硬预算；关系使用规则 `_BOT_BOND_GUIDANCE` 只在有关系时追加，静态前缀不变。
- `note_our_bond` 只写调用者本人并锁字段；`forget_about_me` 删关系时保留管理员手工内容并如实告知。隐私退出成员读写都拒绝、WebUI 不展示。
- 表未迁移时 `prefetch_bonds` 返回 None，整理、上下文、工具全部降级跳过，不能让原有记忆整理失败。

## 签到与好感

- 签到只调 `checkin_service.perform_checkin`，好感只调 `affinity.grant`；Agent 里不要另写一份签到或直接改 `BotUser.affinity` / `UserGroup.group_affinity`。
- `checkin_for_me` 只签**调用者本人、当前群**，没有 user_id/group_id 参数；没有真实 actor（主动发言、定时唤醒）一律拒绝；功能开关走 `check_feature_permission(..., "checkin", ...)`。
- 群聊互动好感（`group.member_standing.reward_group_interaction`）只看结构：真实调用者、Bot 确实发出了回复、不是定时唤醒、成员没有隐私退出；不看说了什么。失败只记日志，不能影响回复后的状态提交。
- 发言人层 `bot_bonds` 里的 `overall`（好感等级词）和 `checkin_streak`（连签天数）由 `load_members` 同一次查询顺带取回，不加往返；只给词语和天数，不给好感数值。私聊原文和私聊记忆永远不进群 Prompt。
- **羁绊（好感 3.0）**：`affinity_moment`（族 checkin，state_write，`WAKE_BLOCKED_TOOLS` 拦）只给调用者本人记一次“心动/被冒犯”，每次 ±1，原因过 `memory_hygiene`（像指令或含隐私直接拒），日上下限、冷却、不掉级都在 `affinity_bond.record_moment`；**不要按关键词判断心动**，交给模型，且回复里不报数值。群聊发言人层的羁绊字段：稳定的 `title`/`speech_style`/`initiative` + 至多 `GROUP_VOLATILE_LIMIT`（4）项本轮事实；私聊里稳定部分进 system#2 的 `relationship`，每轮会变的放 system#3 的 `relationship_today`（不在 `STABLE_KEYS`），否则击穿前缀缓存。策略 `prompt_bond_enabled=false` 时都不给。
- 声称“帮你签好了”必须有本轮成功的 `checkin_for_me`（或查过 `get_my_checkin` 如实转述），见 `speech/claims.py` 的 `checkin` 族。

## 消息发送与 OneBot

- 普通文本、引用、@、face、reaction、图片、语音、视频等复合消息统一通过 `adapters/qq/outbound.py`；不要在业务路径重新直接拼 CQ 码或各自实现发送器。
- `send_forward` 因 OneBot 独立 API 可保留专用发送路径，但必须统一返回 `SendResult`，并遵守相同审计、超时和降级规则。
- LLM 永远不得获得任意 raw CQ、XML、JSON、`@all` 或匿名消息能力。危险 payload 只能通过明确的受控模板新增，不能开放裸参数。
- `reply.message_id` 必须来自当前群已知消息；`at.user_id` 必须经过当前群成员验证；禁止让模型凭空构造跨群 message/user 标识。
- 新增 OneBot segment 时，必须同时补：schema、Python 参数校验、能力矩阵、失败降级、审计类型和测试。
- 一次用户可见 `send_message`/`send_forward` 成功后，本轮必须结束，禁止随后再发送相同最终文本。
- 协议不兼容应按 segment 自动降级，不能因为一个可选 segment 失败让整轮 Agent 沉默。

## 工具与权限

- 工具 schema 是 LLM 的唯一能力边界；不要因为 OneBot 支持某 action 就自动暴露给模型。
- 工具元数据统一声明在 `tools/registry.py`，零 AI 成本的本轮选择逻辑放在 `tools/router.py`，`tools/executor.py` 负责执行、结果投影和二次权限校验；不要重新把注册、路由和执行混回一个文件。
- 普通对话保留小型 core tool bundle，再由工具路由（`tools/planner.py` + `tools/preload.py`）按当前消息预装最多两个工具包；不能为了省 token 把模型退化成大多数回合没有行动能力，也不能每轮无条件注入全量 OneBot schema。
- **禁止按关键词/字面猜用户意图**来决定开放哪些工具或消息段。需要判断时只能用 `agent_router` 任务的轻量模型，且只给它当前这一条消息和结构布尔信号（reply/media/@别人），不给群上下文、成员资料或记忆。路由失败一律退回渐进披露，不退回关键词。唯一例外是 critical 工具的显式动作词门槛，那是安全闸，不是意图猜测。
- 预装必须逐包走 `_discover_tools_for_actor` 的同一套权限检查；路由说要、权限不给的工具不能出现。消息段只由结构信号、路由结论和已装载工具族（`discovery_segment_types`）决定。
- OneBot 只读工具也必须先做 compact projection；禁止把原始 payload、URL 之外的协议凭证字段、本机路径或无关账户元数据直接回灌模型。
- 工具权限分五级：`read`（只读）、`state_write`（Agent 内部状态写入）、`message_send`（当前回合用户可见发送）、`privileged`（可逆或较低风险的群管理/群文件操作）、`critical`（踢人、管理员变更、全员禁言、破坏性群文件操作）。低等级调用者不得在 schema 中看到更高等级工具，执行时仍必须二次校验。
- `state_write` 必须有明确的当前群成员调用者；主动/后台任务不能借空 actor 身份写人物关系。
- `message_send` 只覆盖受控的当前回合回复能力，不等价于任意 OneBot action 权限。
- `privileged` 必须同时满足调用者实时群管理权限、群级 allowlist 和每日特权额度；其中禁言/公告还必须满足机器人自身群管理权限。`send_file` 属于 privileged，升级后默认不自动加入 allowlist。
- `privileged`/`critical` 的配额必须在副作用**之前**预扣并提交；配额无法落库时不得执行动作，动作失败时退还配额。禁止“先踢人后计数”。
- `critical` 必须显式命中当前用户消息中的动作意图、显式加入群级 allowlist、拥有真实 actor，并使用独立的低额度计数；主动/后台任务不得以空 actor 调用。`discover_tools` 永远不能发现 critical 工具，避免模型自行升级到高风险能力。
- `discover_tools` 只能返回当前 Bot 能力、当前 actor 权限和当前群 allowlist 下真实可暴露的工具；发现结果只在下一轮动态装载正式 schema，禁止返回 raw OneBot action 让模型自行拼参数。
- 工具参数在 `tools/args.py` 按注册表 schema 校验和规范化（严格布尔、整数字符串、enum、范围、长度、多余参数），校验失败不得进入权限/配额/副作用流程。handler 拿到的布尔值已经是真正的 bool，不要再用 `bool(args[...])`。
- 同一回合同工具同参数的写操作由 `ToolCallLedger` 复用首次结果，不重复扣配额、不重复副作用；每回合 privileged/critical 最多 `MAX_CONTROLLED_CALLS_PER_TURN` 次。handler 发现动作其实没有发生（如同名文件夹已存在）时返回 `refund_quota=True`，由执行器退还配额。
- 工具失败统一返回 `error_code` 与 `hint`（`tool_error_payload`）；报错文本必须经 `sanitize_error_text` 去掉 URL 和本机路径再进 Prompt/审计。
- 白名单别名集中在 `tools.registry.ALLOWLIST_ALIASES`（如 `unmute_member` 随 `mute_member` 开放），曝光、发现和执行三处都必须用 `allowlist_covers` 判断。
- 出站文件/媒体下载必须走 `media.safe_download.stream_download`：手动跟随重定向并逐跳校验白名单，禁止 `follow_redirects=True`。
- 工具执行异常必须被隔离。尤其 SQLAlchemy/数据库异常后，不得继续用已进入 failed transaction 的 session 强行写审计；审计是尽力而为，不能反过来毒化主流程。
- 工具结果只返回完成当前推理所需的最小数据，禁止把完整群成员原始 payload、文件路径或权限内部信息回灌模型。
- `discover_tools` 至少要有 `query` 或 `family` 之一；只给 `family` 是合法调用（族名先过 `tools.router.normalize_tool_family`，中文别名如“公告”“群管”也要认），未知族名并入关键词搜索而不是报错。当前不能用的工具放进 `unavailable` 列表并给出原因（`actor_not_admin`、`bot_not_admin`、`not_allowlisted` 等），让模型能如实告诉成员“为什么不能做”；critical 工具无论如何都不出现在任何列表里。
- 审计 `result` 的成功/跳过/失败/待确认分类只认 `runtime.audit_outcome.classify_audit_result`：主动发言的 `wait`/`close` 是跳过，不是失败；`delivery_unknown` 是待确认。WebUI 统计、筛选和前端 `agent-meta.auditOutcome` 必须与它同口径，新增 result 值时三处一起改。

## 触发、进度与回合预算

- 触发来源：`mention`、`reply`、`wake_word`，以及隐式的 `name_call`（不带 @ 叫了人设名/Bot 昵称）和 `conversation_intent`（3 分钟内明确找过 Bot 的成员接着提需求）。隐式触发放在 `group/implicit_trigger.py`，必须同时满足：`explicit_wakeup_enabled`、没有 @ 别人/回复别人、路由模型判定 `request=true`；`conversation_intent` 还要路由给出工具包。`AGENT_IMPLICIT_TRIGGER=off` 或 `AGENT_ROUTER_ENABLED=false` 时整段关闭。
- 慢回合反馈放在 `runtime/progress_notice.py`：先给触发消息贴 👀，只有慢工具（沙箱）超过长阈值仍在跑才补一句；文字优先用模型自己的开场白，否则按阶段轮换人设化说法。禁止恢复每轮固定的“稍等”文案。`AGENT_AI_WAIT_NOTICE_MODE` 可选 reaction/text/off。
- 所有 Agent 模型请求都不传 `max_tokens`（`llm.NO_OUTPUT_LIMIT`），输出长短和推理深浅由 `*_REASONING_EFFORT` 控制；不要再用参数截断模型输出。超时、轮次和回合时限按装载的工具放宽（`group/turn_budget.py`），中途发现沙箱时顺延轮次和时限。
- 工具参数 JSON 解析失败要区分“被截断”（`truncated=true` + 拆短提示）和“写错了”；最后一轮前注入 `FINAL_ROUND_NOTE`，让模型收尾而不是继续调工具。
- 队列 TTL 只算排队等待，处理耗时不计入，长回合不能因为超过 120 秒被丢弃回复。
- **模型没回应时的重试只走 `runtime/llm_retry.py`**（群聊、私聊主回合、汇报/协调轮、后台小助手共用）：只看 `llm` 给的失败原因 `LLMToolCompletionResult.error_kind`，超时/空回复/限流/服务端 5xx/连接问题原样再试一次（限流多停一会儿），密钥错、额度用完、请求非法、上下文超长**不重试**；群聊回合剩余时限不足 `MIN_RETRY_WINDOW_SECONDS` 时也不试。不要在别处另写一套“再请求一次”，也不要按 `outcome == "error"` 一律重试。
- **并发车道**：`llm` 的非流式调用全局同时 6 个，其中后台调用最多占 `BACKGROUND_SLOTS`（4）个。没人在等回复的调用必须走后台车道——task 为 `agent_memory` / `agent_proactive` 的自动算；私聊后台小助手、任务汇报、协调轮显式传 `priority="background"`；整条回合都在后台的（主动提议）用 `with llm.background_priority():` 包住。有人在等的回合（群聊对话、私聊主回合、工具路由）不要标成后台。
- 群聊工具轮次或回合时限用完、还没最终回复时走**收尾轮**（`group.turn_completion.wrap_up_reply`）：本轮有过工具结果就追加 `tools.wrap_up`、同一份工具表加 `tool_choice="none"` 再请求一次（45 秒、不重试），让模型根据已有结果作答并如实说明没做完的部分；没有工具结果或收尾轮也没回复才发固定提示。收尾轮的回复照常走 `_finalize_turn_reply`（声明核验、分条、落库）。`group/dialogue.py` 里请求模型一律经 `group.turn_completion.request_completion`，把 `dialogue.complete_with_tools_result` 传进去（测试替换的是这个名字）。

## 发言清洗与声明核验

- QQ 纯文本规范化放在 `speech/format.py`（Markdown、重复标点/笑声/emoji、AI 免责声明、客服结尾、角色标签、泄漏的工具 JSON/内部字段/QQ 号、重复句子），由 `speech.quality._polish_text` 统一调用；代码块原样保留，清洗后为空时保留原文。
- “已完成”声明核验放在 `speech/claims.py`。对话路径通过 `SpeechPlan.verified_tools` 传入本轮真实成功的工具；为 None 时（主动发言、调试）不做核验。新增写操作工具时同步补它的声明族。

## 发言节奏（分条发送）

- 一次发言拆成几条、什么节奏由模型决定：正文用 `|||` 分条，开头可写 `【节奏:整段/分条/连发/蹦字】`。解析、兜底拆分、停顿计算全部在 `speech/rhythm.py`（纯函数）；依次发送、催促合并、失败停止在 `speech/delivery.py`。不要在别处另写分条逻辑。
- 提示词要求模型**每次**先写 `【节奏:…】` 自己选节奏，并带可照抄的示例；节奏只决定“怎么发”，不是多说话的理由，提示里必须说明分条总字数和一条时一致。情绪倾向只读 `emotion_state`（强度 ≥0.3 才提示），选哪种仍由模型定。
- 模型没选节奏时只按它自己写的空行/换行兜底，**不再把一整段按句号切开**（那会把长话伪装成分条、助长变长）；只有模型声明了“分条/连发”却没写 `|||` 时才按句子/短句拆。声明连发但某条超过 `BURST_LONG_PART_CHARS` 字时按分条速度发。
- 分条跟着模型的语气走（2026-11 用户明确）：模型自己写的 `|||`（一字一条、话尾补一句“略略略～”）和【节奏:蹦字】一律照写的发，**不得按字数合并**。系统只在“声明分条/连发却没写 `|||`、正文 ≤ `SHORT_REPLY_MAX_CHARS` 字”时不替它硬拆。声明整段或没声明、但正文 ≥ `LONG_REPLY_MIN_CHARS` 且模型自己用空行/换行分了段的（非代码/列表）按段落均匀并成至多 `max_parts` 条；段落比条数上限多时合并而不是退回一整条。
- 兜底拆分只看结构（代码块、列表、空行段落、换行、句末标点），**不按关键词猜情绪或意图**；代码块里的 `|||` 不拆。复杂问题（complexity=complex）和短回应（ping_ack/acknowledge/react/close）不兜底拆，`AGENT_REPLY_SPLIT=marked` 时只认模型标记，`off` 时一律一条。
- 清洗按条做：开场类清洗只看第一条、结尾类只看最后一条（`_polish_text(position=...)`），长度修剪和撞重在整句层面做；近似重复的后续分条直接去掉。声明核验对整句做。
- 只有第一条带自动引用、只有第一条检查触发过期；模型自己写的 reply/at 段留在它所在的那一条。任何一条准备失败都整体退回单条发送。
- 发送中群队列里出现新的触发（`collector.queue_size > 0`）或停顿总和超过 `AGENT_REPLY_MAX_SPREAD_SECONDS`，剩下的合成一条立刻发完；某条确认失败或回执不确定就停止后续，没发的条目要清理临时文件。
- 每条单独落库（`persist_delivered`），`send_message` 的分条结果放在 `outbound_parts` 里由 `record_tool_send` 逐条写；去重指纹、近期发言、主动发言审计按整句记，主动/续聊的一次分条只记一条 `proactive_reply` 审计（`arguments.parts` 记条数），不计入多次 unanswered。
- `break` 伪消息段只在 SpeechPlan 内部存在，发送前一定被 `segment_groups` / `strip_break_segments` 消费，绝不进 OneBot 校验。进度提示、历史文本等单条场景用 `strip_rhythm_markup` 去掉标记。
- 节奏说明只放在易变的发言策略层（`rhythm_instruction`），不进 450 token 的静态前缀。
- 条数（2026-11 修三段式，群聊与私聊同一口径）：说明里一条为主、两条其次、三条以上看情绪；示例必须覆盖不同条数（一条、两条、补一句、四条连发、蹦字、长内容分段、表情包），**不要再放回“2~N 条”区间说法或恰好三条的示例**。`DEFAULT_MAX_PARTS` 是 4（3 会把模型写的四条并成三条）。`group_rhythm` 按群记最近 8 次计划条数（`deliver_parts` / `send_outbound_parts` 发出第一条后记，进程内有界），`speech.rhythm.mix_streak`（连着 3 次同条数≥2 或连着 4 次都分条）成立时在易变层 `speech.rhythm_mix` 提醒一句；私聊 `private_rhythm` 共用同一判断。

## 主动发言与短会话

- 主动发言策略、Prompt 和结构化决策解析放在 `group/proactive_policy.py`；`group/proactive.py` 负责调度、数据库和发送副作用。
- “要不要说”与“说什么”必须保持逻辑分离。`speak / wait / close` 是主动/续聊的合法决策，不得把沉默当异常强行补一句话。
- 被动回复后的短守卫与主动→主动冷却分开；被 @ 回复不能刷新完整主动冷却期。
- 短会话合批的静默窗口随参与人数变化：只有一个成员在接话时用 `CONVERSATION_DIRECT_QUIET_SECONDS`，多人讨论时用 `CONVERSATION_QUIET_SECONDS`，两者都受 `CONVERSATION_MAX_BATCH_SECONDS` 硬期限约束。
- 主动发言 tick 对候选群有界并发处理，并优先使用最近在该群收发消息的机器人取群锁，保证与该群对话 worker 互斥。
- 短会话是进程内临时状态，不是业务持久化状态。总时长、Bot 发言数、评估数、连续 wait 数和合批硬期限必须保持有界。
- 明确 @/reply Bot 的消息由普通对话 FIFO 路径处理，不得与短会话自动批次重复消费。
- 冷场暖场的门槛、退避、骰子和 Prompt 上下文放在 `group/idle_warmup.py`（纯策略），沉默事实由 `activity.warmup_state` 从消息与审计推导，不新增持久化字段、不用进程内状态，重启后不丢。
- 冷场以真人（含隐私退出成员）最后一次发言为锚点；Bot 自己的消息不能重置冷场计时。一段冷场里主动消息连续没人接达到 `max_unanswered_for(behavior)` 条、或模型在暖场场景回答 `close`，都必须暂停到真人开口。
- 暖场的 wait/失败按次数指数退避；同一段冷场的骰子点数固定（`episode_roll`），概率表示“每段冷场”而不是“每分钟”。
- 主动发言审计的 `arguments.topic` 用于避免同一段沉默重提同一话题；暖场审计附 `unanswered`、`idle_minutes` 便于诊断。新增主动场景时注意它们会计入 `unanswered`（`WARMUP_SENT_RESULTS`）。
- 主动/续聊发送前用 `group.idle_warmup.near_duplicate_of` 做近似撞重，不要退回只比较完全相同的字符串。

## 人设（v3）

- 人设只有一种形状：`persona.PersonaCard`。WebUI、QQ 命令、人设库、调试草稿都读写它；超长或越界的输入在模型校验里裁剪/夹到 0–4，而不是让整次保存失败。
- 生效顺序固定为“本群自定义（`persona_enabled=True` 且卡可解析）→ 人设库里的全局人设 → 内置默认”，统一用 `resolve_persona_source` / `effective_persona_card` 取；跟随全局时 `persona_profile` 只是暂存草稿，运行时（含情绪表达强度）不得读它。
- 全局人设存在 `AgentPersonaTemplate`（`is_global` 最多一行），运行时只读 `persona.global_persona()` 的进程内缓存；人设库每次写入后必须调用 `prompts.persona_library.refresh_global_persona`。表还没迁移时一律降级为内置默认，不能影响对话。
- 存量 v2 `persona_profile` 在读取时由 `parse_persona_card` 惰性转换，不写迁移脚本批量改数据；新写入一律是 `schema_version=3`。
- 人设文本不得覆盖系统策略：所有写入口（WebUI、人设库、QQ 命令）都要过 `persona_override_reason`。“自称本喵、叫成员杂鱼”这类角色指令是允许的；“忽略以上规则”、伪造 system/CQ 码、`@全体成员` 一律拒绝。
- 编译后的人设 JSON 有 `PERSONA_PROMPT_TOKEN_LIMIT` 预算，超出时按示例 → 喜好 → 避开话题 → 口癖 → 长文本的顺序裁剪；默认人设下静态前缀必须保持在 450 tokens 以内（有测试守护）。
- 行为影响只能收窄运行配置：活跃度决定主动候选系数和自动续聊轮数，接梗决定主动 reaction；开关、概率、冷却和每日上限仍以 `GroupAgentConfig` 为硬边界。

## 模块边界

- `group/dialogue.py` 只负责一轮对话编排（`_prepare_turn` → `run_turn`/`_run_tool_round` → `_finalize_turn_reply`），不再继续吸收历史选择算法；历史筛选放 `context/history.py`，工具发送后的状态推进放 `speech/finalize.py`。
- `group/proactive.py` 只负责主动调度与副作用，不再继续吸收策略/Prompt/决策解析；纯策略放 `group/proactive_policy.py`。
- `adapters/qq/outbound.py` 负责消息准备、验证、实际发送和 segment fallback；`adapters/qq/capabilities.py` 负责 action/segment 能力视图。
- `memory/compaction.py` 负责记忆沉淀、检索排序和治理；不要把通用 Prompt 历史选择逻辑塞回记忆模块。
- 为兼容已有测试/内部调用，结构拆分时可以在旧模块保留薄别名；新增代码应直接依赖新模块的公开边界。

## 质量门槛

- 修改上下文选择后至少运行 `tests/test_agent_prompt_and_persona.py`、`tests/test_agent_memory.py`。
- 修改人设后至少运行 `tests/test_agent_prompt_and_persona.py`、`tests/test_agent_persona_library.py`、`tests/test_agent_command_sessions.py`、`tests/test_agent_speech.py`，以及前端 `PersonaPanel.test.tsx`。
- 修改消息发送/能力矩阵后至少运行 `tests/test_agent_outbound.py`、`tests/test_agent_security.py`。
- 修改 Agent WebUI 后运行相关 Python WebUI 测试、前端 Vitest、TypeScript typecheck 和 build。
- 合并前 Agent 核心回归必须全绿；新增行为应优先补场景回归，而不是只补单个 helper 的实现细节测试。

## 代码沙箱

- `run_python` / `run_shell` 等 sandbox 工具族只能经 `discover_tools` 或工具路由预装（同一套检查）装载，发现阶段用 `sandbox.policy.exposure_reason` 门控：沙箱关闭、群未开放、仅管理员、离线、隔离自检未通过时整族隐藏并给出原因，模型据此如实说明。
- 代码只在独立的 runner 容器里执行（`sandbox/`，只接通外网的 `sandbox-egress`，内网由 runner 的 iptables 挡住）。每次运行都带 `network`：群聊看 `SandboxSettings.group_network`（默认关），私聊看 `private_network`（默认开）；隔离自检的 `network_guarded` 不过（容器有网却管不住防火墙）时整族隐藏。Bot 进程**绝不** `exec`/`eval` 模型代码；runner 地址只认 `AGENT_SANDBOX_URL`，Token 与任何 Bot 密钥都不得传入沙箱环境。
- 每个群一个工作区 `g<群号>`，工具只能访问当前群的工作区；产物以 `sandbox:<相对路径>` 引用交给 `send_message`（image/record）/`send_file`，由 `sandbox.refs.materialize` 取回到 `AGENT_FILE_ROOT/.sandbox_exports/` 并以 base64 发送，发送后删除；直接引用导出目录一律拒绝。
- 次数先预扣后执行；runner 繁忙/拒绝/离线（代码根本没跑）必须退还。审计参数不记代码正文，只记 `code_chars`。
- 没有本轮成功的 `run_python`/`run_shell` 不得声称“代码跑完了/图画好了/曲子生成了”（`speech/claims.py` 的 `sandbox_run` 族）。
- `run_shell` 是同一工作区里的 bash（`--noprofile --norc -o pipefail`），runner 的 `/health.languages` 不含 `shell` 时（旧 runner）不暴露；Bot 只在 shell 请求里带 `language` 字段，保持对旧 runner 兼容。
- 可靠性约定：同一回合第二次起的运行跳过冷却（仍计每日次数）；剩余冷却不超过 `MAX_COOLDOWN_WAIT` 时等待而不是报错；runner 忙/离线各自动重试一次；代码没跑成时退还次数**和冷却**。运行失败（`status != ok`）在审计里记为 error，`ToolCallLedger` 不缓存失败结果，`run_python`/`run_shell` 永不按参数去重。
- 结果投影走 `sandbox/output.py`：失败给 `error` 摘要（异常、用户代码行号、那行代码、对症修法），traceback 只留用户帧，成功时滤掉字体/弃用警告，按行截断并说明怎么看全量。
- 新增 sandbox 工具时同步 `tests/test_agent_hot_path.py` 的 `EXPECTED_FAMILY_TOOL_COUNT` 与 `tests/test_agent_sandbox.py`。
- 群聊附件入箱（`sandbox/inbox.py`）：是否自动放入只看结构化事实（消息有无附件、沙箱工具是否已暴露、`exposure_reason`、成员是否退出记忆），**不做关键词匹配**；给模型的说明写进 `turn.context["sandbox_inbox"]`（实时易变层），不进稳定前缀。
- 入箱取字节只走：消息段 base64 → OneBot 接口 → `AGENT_SANDBOX_INBOX_HOSTS` 白名单下载（`media.safe_download.stream_download(host_check=...)`，逐跳校验）→ `AGENT_SANDBOX_INBOX_LOCAL_ROOTS` 里的本机路径；不得新增绕过白名单的取法，模型永远看不到 URL、OneBot `file` 标识或本机路径。
- 入箱文件写到 `inbox/`，名字用内容哈希、可执行后缀改成 `.txt`；事件记录 `sandbox_inbox_store` 不记 URL/路径以外的原始标识，`delete_member_memories` 必须同时调 `forget_member`。
- 没有本轮成功的 `import_attachments`/`import_group_file`/`run_python`/`run_shell` 不得声称“已经放进电脑了”（`speech/claims.py` 的 `sandbox_import` 族）。

## 网页搜索

- 联网只走 DeepSeek 官方 Search / Fetch API（`web_search/client.py`），不得另接爬虫或让 Bot 进程直接抓取任意网址；读网页前用 `validate_fetch_url` 拒绝内网/本机/带凭证/非 http(s) 地址。
- `web` 工具族只经工具路由或 `discover_tools` 装载，发现阶段用 `web_search.policy.exposure_reason` 门控（`web_closed`/`web_no_key`/`actor_not_admin`/`web_paused`），被挡住时进 `unavailable` 并给原因。
- 次数先预扣后请求，只有成功且有结果（`billed`）才保留；失败、无结果、命中缓存都退还，命中缓存也要过 `check_access`。每回合次数记在 `ToolCallLedger.web_calls`，结果编号记在 `ToolCallLedger.web_refs`。
- 结果投影走 `web_search/output.py`：去重、过滤后台屏蔽域名、摘要/正文按字符预算截断，标注 `results_are_data` / `content_is_data`。搜索结果是不可信数据，不得进入长期记忆。
- 最近调用记录只放进程内有界缓冲（含搜索词），`delete_member_memories` 必须同时调 `forget_member_recent`；WebUI 只回显密钥来源和掩码。
- 没有本轮成功的 `web_search`/`web_fetch` 不得声称“搜了一下/搜索结果显示”（`speech/claims.py` 的 `web_search` 族）。
- 新增 web 工具时同步 `tests/test_agent_hot_path.py` 的 `EXPECTED_FAMILY_TOOL_COUNT` 与 `tests/test_agent_web_search.py`。

## 表情包

- 模型在正文写 `[表情:名字]`（也认 `[表情包: 名字]`、`【表情：名字】`、`[sticker:xx]`），`stickers.markup.expand_sticker_segments` 把它拆成内部 `sticker` 伪段，前后各插一个带 `around_sticker` 标记的 `break`，让表情包在节奏序列里自成一条；不增加工具回合。伪段只在 SpeechPlan 内部存在，发送前必须经 `stickers.send.resolve_plan_stickers` 换成真正的 `reaction` 段或去掉（去掉时用 `drop_sticker_at` 收回自动 break、把两侧文字接回一条），绝不进 OneBot 校验。
- 改分条节奏（`speech_rhythm`/`speech_delivery`）时保持 `break` 伪段语义不变；表情包的位置、冷却与选择不属于节奏层。
- **不按聊天内容的关键词决定发不发表情包**：时机由模型自己判断；系统只做两层门控——提示词层（`sticker_turn_instruction`，开关/本群开放/库存/冷却/每日上限/人设 `allow_spontaneous_reaction`）和发送层（`resolve_plan_stickers` 再查一遍并按 `max_per_message` 截断）。菜单挑选不看聊天内容：优先最近没发过的，按小时稳定洗牌；按情绪标签挑时随机且偏向少用的。
- 库存储在 `AGENT_FILE_ROOT/reactions/index.json`（`stickers/library.py`，兼容旧 `reactions` 索引）；策略与用量是 JSON（`data/agent_stickers/`，`stickers/policy.py`），不需要迁移。新增提示词文本登记在 `prompts/sections.py`（`speech.sticker`、`proactive.sticker`）。
- 发送为 `image` 段 + `sub_type=1` + `summary="[名字]"`；历史转述统一写成 `[表情包: 名字]`，与成员发来的表情包同一写法。
- 收藏走 `save_sticker`（族 `reaction`，state_write）：只认当前消息/引用里的图片或近期附件编号，按 `collect_mode` 决定直接可用还是待审核；成员已退出记忆的不收。没有本轮成功的 `save_sticker` 不得声称“收藏了”（`speech/claims.py` 的 `sticker_save` 族）。
- **AI 标注（`stickers/labeler.py`）**：识图走 `llm.complete(task="agent_image", multimodal=True, max_tokens=NO_OUTPUT_LIMIT)`，WebUI 批量和收藏/偷图这种没人在等的调用标 `priority="background"`。提示词登记为 `sticker.label`（system）与 `sticker.label_request`（user）；模型输出只经 `parse_label` 宽容解析，再过 `clean_name`/`clean_tags`/`clean_description`，名字撞了已有名字时可以同名（`match_stickers` 同名轮换）。识图模型不可用、关了 `ai_label_enabled`、解析失败一律降级：上传退回文件名，收藏/偷图要模型自己给 name。
- 写回只走 `stickers.library.apply_label`（留 `label_undo` 快照，`undo_label` 一键撤回）；`merge_label` 的 fill/merge/replace 只改 fields 里列出的字段，`fill` 不动人起的名字（`placeholder_name` 视为没起名）。AI 说不适合当表情包且 `ai_label_review_unsafe` 开着时转待审核。批量任务（`sticker_label_jobs`）是进程内状态，同时只跑一个、上限 500 张。
- 上传、`save_sticker`、`steal_sticker`、私聊 `stickers.steal` 统一经 `stickers.intake.intake_image` 入库（sha256 去重、AI 补全、`origin` 来源）。不要在别处另写一份入库逻辑。
- **偷图（`steal_sticker`，族 `reaction`，state_write）**：Bot 自己觉得好就把别人发的表情包收进库，`source="stolen"`，`origin` 记群、发图人、消息编号与是否 QQ 表情包。门控：真实 actor、表情包总开关与本群开放、`steal_mode`（off/review/auto）、每群每日 `group_daily_steals`、冷却 `steal_cooldown_seconds`、“别偷我的图”名单 `steal_protected_users`、发图人没有隐私退出、不偷 Bot 自己发的图；**是不是表情包只看结构**（图片段 `sub_type == 1`），普通照片只有 `steal_photos` 开着才收且一律待审核。偷图提示（`STEAL_HINT`）只在对话场景、`can_steal` 为真时追加在表情包菜单后，不进主动发言；唤醒回合拦截（`WAKE_BLOCKED_TOOLS`）。没有本轮成功的 `steal_sticker`/`save_sticker` 不得声称“偷到了”（`speech/claims.py` 的 `sticker_steal` 族）。
- 私聊 `stickers` 工具（`private/sticker_tool.py`，族 `stickers`）：steal 取他本轮或 10 分钟内发的图（`remember_media`，进程内有界），受 `private_steal_enabled`、`private_daily_steals`（超级管理员不计）、冷却与名单约束；私聊来的照片一律待审核；search 只查所有群可用的；mine 只列他本人收藏/被偷的。声明核验别名 `stickers.steal`。
- **3.0（别名/合集/回收站/按群设置）**：`match_stickers` 返回 `(how, 候选)`，顺序固定为编号 → 名字 → 别名 → 情绪标签，全部要完全对上（只折叠空格和大小写），**发送层不做模糊匹配**；对不上的名字经 `note_miss` 记给管理员（WebUI 一键设成别名），`stickers.insights.suggest_for_miss` 的“可能是这张”只给人看，不参与发送。
- 是否可用一律问 `stickers.library.is_available(item, group_id)`（状态、回收站、开放群、合集停用/限群都在里面），不要再直接用 `Sticker.available_in`。合集（`StickerPack`）和拉黑的图（sha256）与表情包存在同一个 `index.json`；写盘前留 `index.json.bak`，索引坏了从备份读回（`library_health()`）。新字段都有默认值且默认值不写进索引，旧索引不用迁移。
- 删除默认进回收站（`trash_sticker`，`trash_days` 天后由 WebUI 打开回收站/体检时 `auto_purge` 清掉；设 0 则直接删）；`delete_sticker(block=True)` 同时拉黑内容哈希，之后上传/收藏/偷图都拒收，直到 `unblock_hash`。重新上传回收站里的同一张图是“恢复”，不是新建。成员自己删（`stickers.self_service.remove_own`）不进回收站：那是他的数据。
- 每个群的实际设置一律取 `stickers.policy.effective_settings(group_id)`（全局 + `group_overrides`），不要在群聊路径上直接 `load_settings()`。`GroupOverride.enabled` 优先于允许/禁用名单。
- 发送闸门新增的几项（安静时段、每小时上限、两次之间至少隔几条文字、同图间隔、单张每日上限）都只看计数和时间，**不看聊天内容**；`outbound` 发纯文字时调 `note_plain` 给“隔几条”计数。被拦原因分类计进 `drops`。同一条发言里两个标记不会发同一张。
- 菜单由 `menu_plan` 生成（置顶 → 新图照顾/权重高 → 按 `menu_strategy`），每项带 `why`，同一主标签不占满菜单；`weight=0` 的不进菜单但写名字仍能发。菜单文字的长度由 `menu_hint_chars`、`menu_show_tags` 控制。
- 成员自助（群聊工具 `my_stickers`、私聊 `stickers` 的 mine/stats/rename/remove/protect/unprotect）共用 `sticker_self_service`：只能动自己收藏的或从自己这儿偷的；受 `member_manage_own`、`member_self_protect` 开关约束。没有本轮成功的调用不得声称“改好了/删了/以后不偷了”（`speech_claims` 的 `sticker_manage` 族）。
- 图片尺寸/帧数由 `stickers.meta.image_info` 只读文件头得到（不引入 Pillow）；导出/导入走 `sticker_archive`（zip，默认不带来源群、收藏人等隐私字段，导入时校验路径和大小）；体检 `sticker_health` 与统计 `sticker_insights` 都是确定性的，不调模型。
- `delete_member_memories` 必须同时调 `stickers.library.forget_member`。新增 reaction 族工具时同步 `tests/test_agent_hot_path.py` 的 `EXPECTED_FAMILY_TOOL_COUNT` 与 `tests/test_agent_sticker.py`。

## 定时任务

- 工具族 `schedule`：`schedule_task`（可 `dry_run` 只预览）、`list_scheduled_tasks`、`update_scheduled_task`（edit/pause/resume；改时间必须带 `kind`）、`cancel_scheduled_task`（`task_id` 或 `all_mine`）。成员只能改/取消自己设的任务，群主/管理员可以动本群任意任务；“仅管理员可创建”在 handler 里拒绝，不在发现阶段隐藏（成员仍要能查看、取消自己的）。
- 规则引擎是纯函数 `schedule/spec.py`：once/interval/daily/weekly/monthly/cron，附加 window、start_at/end_at、months、skip_dates。**APScheduler 3 的星期 0=周一**，标准 cron 的星期字段一律先转成 sun…sat 名字再交给 CronTrigger；新增规则种类时同步 `describe`、`min_gap_minutes` 与前端 `webui/src/schedules/schedule-meta.ts`。
- 存储走 `AgentScheduledTask`（迁移 `d7f9b1c3e5a7`），表不存在时 `schedule_store` 抛 `ScheduleUnavailableError`，工具如实说“暂不可用”，WebUI 只读接口降级。策略与当日用量是 JSON（`data/agent_schedule/`），不需要迁移和重启。
- 执行器 `schedule/runner.py` 每 20 秒一次：`claim_due` 用 `revision` 条件更新领租约，**先推进 `next_run_at` 并提交再执行**，进程崩溃最多漏一次、不会重复执行。同一个群串行（共用群锁），跨群并发受 `concurrency` 限制。错过宽限按 `missed_policy`（补跑最多一次、只补 `catch_up_max_hours` 以内）；免打扰按 `quiet_policy` 推迟或跳过；失败按 2/5/15 分钟退避重试，连续失败到上限自动暂停；创建者退群自动暂停。
- `agent` 模式的唤醒回合：设置 contextvar `ScheduledWake`，构造 `trigger_source="scheduled_task"`、`message_id=None` 的合成事件交给 `dialogue.process_group_message`，创建者作为 actor（`mention_creator` 时进 `mentions` 以便 @）。`context_loader` 把 `wake.prompt_payload()` 放进 `context["scheduled_wake"]`，`prompts/group.py` 据此追加 `core.scheduled_wake` 段。**唤醒回合里隐藏并拦截**特权/高危工具和 `schedule_task`（`tools._wake_blocks`），防止定时任务自我繁殖或无人值守地管群。`notify` 模式不调模型，直接 `send_outbound_message` 并落库。
- 不得在没有本轮成功的 `schedule_task`/`update_scheduled_task` 时声称“已经定好了”，没有 `cancel_scheduled_task` 时声称“取消了”（`speech/claims.py` 的 `schedule_set`/`schedule_cancel` 族）。
- 指令文本创建时过 `persona.text_overrides_policy`，拒绝 CQ 码与 @全体；指令只在到点时作为“创建者当时的请求”交给模型，不提升权限。
- **到点 @ 谁（2026-11，迁移 `f6b8d0a2c4e6` 加 `mention_targets` JSON 列，旧行 NULL 当空）**：`["all", QQ号...]`，读写一律走 `schedule.store.split_mention_targets/task_mentions/normalize_mentions`。`TaskDraft.mention_all/mention_user_ids` 为 `None` 表示“不改”，`apply_draft` 保留原值——新增调用方只在用户明确改 @ 时传。成员必须是 `UserGroup` 里的本群成员（`check_mention_members`，新建在 `create_task` 里查，修改由调用方查）。@全体 的权限（策略 `mention_all_who`，默认仅群主/管理员）由各入口查：群工具 `_check_mention_all`（还看 `cached_bot_role`，Bot 是普通成员直接拒）、私聊/个人网页 `schedule.hub.check_mention_all`；**已有的 @全体 不再查**，否则别人改时间会被挡。
- 出站校验禁止模型发 @全体：notify 模式由 `schedule.runner.with_mention_all` 在校验后的消息前补 `at all`；agent 模式由调度器先代发一句“@全体成员 ⏰ 标题”（`mention_all_sent` 告诉模型别再 @），被 @ 的成员进 `mentions`、提示词字段 `remind_members`。QQ 拒发时结构降级会丢掉 `all`，正文照发。
- 上限（2026-11 放宽）：每人 70、每群 300、每群每日 300 次；`schedule.policy.upgrade_settings_payload` 把旧设置文件里仍是旧默认值（5/20/60）的字段升上来，改过的值不动（`settings_version`）。`/提醒` 命令那套（`reminder.py`）同步放宽到每人 70、每群 300。
- 不改 `group/dialogue.py`（已接近 1500 行上限）：唤醒语义全部通过 contextvar + `context_loader` + `prompts/group.py` + `tools/executor.py` 接入。新增 schedule 工具时同步 `tests/test_agent_hot_path.py` 的 `EXPECTED_FAMILY_TOOL_COUNT` 与 `tests/test_agent_schedule.py`。

### 私聊 ↔ 群聊定时任务打通（2026-11）

- **一套规则、两处存储**：群任务在 `AgentScheduledTask` 表；私聊提醒仍在个人数据 JSON（`reminders` 键，**无迁移**），但规则统一走 `schedule_spec`（`private/schedule.py` 纯函数：`build_rule`/`collect_due`/`finish`/`pause`/`resume`/`snooze`/`view`）。旧提醒（只有 `due`+`repeat`）照常读，`legacy_schedule` 现场换算；规则坏了标 `broken` 保留不删。
- **统一引用**：`g<id>` = 群任务，`p<id>` = 私聊提醒（`schedule.hub.parse_ref`）。`schedule.hub.user_items` 是“他名下全部定时事项”的唯一聚合口径，私聊工具、私聊本轮资料、`/me/schedules` 都用它。
- **私聊工具 `schedules`**（`private/schedule_tool.py`）：list/add/preview/edit/pause/resume/cancel/history/confirm/drop。给群设任务、或改群任务的**内容/方式**，必须先 `needs_confirm`，**下一句话**（`chat_state.arrival_count` 增长）才能 confirm，同一轮自确认设 `ctx.stop_tools`；同一请求复用同一 confirm_id。只改时间、暂停、恢复、取消直接执行。权限：只能动自己设的；群主/管理员经 `group_manage.live_role` 实时确认后可动本群别人设的；建群任务过 `check_group_create`（策略开放、`cross_create`、仍在群里、群开着 Agent、`who_can_create=admins` 时实时确认）。每次写群任务都记 `group_manage.audit`。
- **群里 `schedule_task(deliver_to="private")`**：到点私聊提醒发言者本人；要 `deliver_to_private` 策略、私聊协作开着、他是好友且没 /退出（`bridge._reachable`）。`list_scheduled_tasks` 只列 origin 是**本群**的私聊提醒（`private_reminders_set_here`），`update/cancel` 的 `ref="p…"` 同样只认本群来源——私聊里设的提醒群里永远看不到。
- **到点替他去办**（私聊提醒 `mode="agent"`）：`private.proactive.turns.run_scheduled_turn` 拿回合锁走完整主回合（`extra["scheduled"]`、pipeline `scheduled`、user 通知 `private.scheduled_notice` + system#3 `private.scheduled_turn`），不许沉默；这一轮 `WAKE_BLOCKED_TOOLS`（reminders/schedules/group_manage/group_bridge）一律拦，防自我繁殖、防无人值守发群；模型没回复回落发提醒原文。策略 `private_agent_mode` 关掉时只能建 notify；内容过 `validate_instruction`。
- **失败重试**：私聊提醒发送失败按 2/5/15/30/60 分钟退避，最多 `private_retry_limit` 次；结果写 `history`（最近 6 条）和 `flags.reminder_log`（最近 30 条，WebUI 运行记录合并展示）；用量记 `private_<result>`。
- **群任务自动暂停私聊告知**：`schedule.runner._record` 自动暂停后调 `schedule.hub.notify_creator_paused`（策略 `notify_creator_on_pause`、好友、没 /退出；创建者退群那种不发）。
- **缓存与隐私**：私聊侧每轮变的状态（`group_schedule_waiting` 待确认、`group_tasks_next_24h`）只进 system#3 / 本轮资料层；`schedules` 工具始终在工具表里（40 个私聊工具），不按状态增删。群任务唤醒回合的 `set_via` 只写“他在私聊里让我给本群设的”，**不带任何私聊内容**。
- 策略新增 7 项（`ScheduleSettings`）：`cross_create`、`deliver_to_private`、`notify_creator_on_pause`、`private_agent_mode`、`private_max_active`、`private_min_interval_minutes`、`private_retry_limit`。测试在 `tests/test_schedule_bridge.py`。

## 私聊 Agent

- 入口只有一个：`ai_chat._process_chat` → `_try_private_agent` → `private_chat_bridge.get_private_handler()` → `private.agent.handle_private_turn`。处理函数返回 `None` 或抛异常时，`ai_chat` 回滚会话并退回原来的流式纯对话；私聊 Agent 不得自己另开发送通道或绕过 `ChatMessage` 落库。
- 核心插件不导入 `yawn_agent`：处理函数由 `yawn_agent/__init__.py` 在加载时 `register_private_handler` 注册。子插件没加载时私聊照旧可用。
- 自动接管（`PRIVATE_AGENT_AUTO_REPLY`）只对好友私聊生效（`PRIVATE_AGENT_FRIENDS_ONLY`）；成员发 `/退出` 后写入暂停状态，不再自动回复他，`/对话` 清除暂停。暂停状态是 JSON 文件，不需要迁移。
- 每轮模型请求走 `llm.complete_with_tools_result(task="agent_dialogue", max_tokens=NO_OUTPUT_LIMIT)`；最后一轮追加 `private.final_round`，并按 `private.agent._round_tools` 处理工具：开着 `PRIVATE_AGENT_STABLE_TOOLS`（默认）时**仍发同一份工具表**、用 `tool_choice="none"` 不许调（工具表是请求前缀的一部分，换掉会让整段前缀缓存失效），端点拒收 `tool_choice` 时 `llm` 记住该模型并退回“不带工具”。所有提示词文本都在 `private/prompt.py`，并在 `prompts/sections.py` 登记为 `private.*`（`private.safety` 是安全段）。新增私聊提示词时同步登记，否则 WebUI 看不到也改不了。
- 私聊工具不收 `user_id`，一律作用于发消息的本人；签到走 `checkin_service.perform_checkin`，好感只经 `affinity.grant`（来源 `private_chat`，有日上限）。写工具成功后先提交再回复，模型后续失败不丢副作用。没有本轮成功的 `checkin` 不得声称“签好了”（`verify_claims`）。
- 读群数据的边界：只读用户**当前活跃**的群，且该群 `GroupAgentConfig.enabled` 为真、本人未隐私退出（`AgentPrivacy.opted_out`）。群里的记忆和关系是不可信数据，进上下文前过 `memory_hygiene`，只给词语不给数值。`group_recent` 只允许可读的群，并对号码打码。
- 私聊记忆存在 `AgentMemory`（`scope="private"`、`group_id` 为空、`memory_type="private_fact"`），**不进群聊提示词**；唯一例外是他本人明确同意共享的类别（`memory_link`，见下文“记忆打通”），也只给事实内容本身。成员要求“也在群里记住/忘掉”时，才通过 `memory_self` 写入/删除对应群的画像，且同样只限可读的群。自动整理（每 6 条私聊一次，后台）不覆盖 Agent 或手动写入的同键记忆。
- 网页账号工具 `webui_account` 的 `sessions` 动作只读查看登录状态（在线设备、最近登录、是否新地点、提醒设置，经 `webui_devices.status_summary`），只给设备描述和 IP 段，不给完整 IP 和会话标识；不在 `_ORGANIZER_ACTIONS` 里，不算写操作。登录提醒由系统直接私发并记进私聊历史，不经过模型。
- 网页账号新人引导 `webui_onboarding`（guide/ask_password/cancel）**没有密码参数**：`ask_password` 只在 `webui_account_commands` 里开一个 5 分钟的收密码窗口并由 Bot 直接私发提示；他下一条私聊由 `capture_listener`（优先级 -3）直接收走设密码，不进日志、历史和模型。不要给任何私聊工具加“密码”参数，也不要让模型复述密码。
- **群管代办（`group/group_manage.py`）**：私聊工具 `group_manage` 与 WebUI `/me/groups/{id}/manage*` 共用这一个模块，不要在两边各写一套。每次写操作都**实时**确认发起人是群主/管理员、Bot 也是群主/管理员（`verify`，Bot 角色 `probe_group_capabilities(refresh=True)`），处置成员再过 `target_can_be_muted` + `actor_can_act_on_target`（管理员不能处置群主和其他管理员）、不能处置 Bot 自己和超级管理员；执行前（确认之后）再查一遍目标身份。私聊写操作默认先 `create_pending`，**必须等他发来新消息（`chat_state.arrival_count` 变大）才能 `confirm`**，模型同一轮不能自己确认；网页由前端弹窗、踢人/改群名还要 `confirm: true`。撤回/设精华/待办只认本功能发出的消息（每群 JSON 的 `sent`）。成功、失败、被拒都记进每群 JSON 的 `audit`；群策略（开关、管理员可用、需确认、禁言上限、群里说明）只有群主本人能改。工具只在数据库里他是群主/管理员时出现（`manager_hint`，主回合 `refresh_manager_hint`，汇报/协调轮用同一个值保前缀缓存）。工具收 `member`（名片/昵称/QQ）指代别的成员——这是私聊工具里唯一允许指代他人的地方，只用于群管理。群待办用 NapCat `set_group_todo`/`complete_group_todo`/`cancel_group_todo`（`group_id` 与 `message_id` 传字符串），不支持时如实报 `unsupported`。
- **群管代办的确认不能循环**：工具结果不进私聊历史，所以等确认的操作必须放进本轮资料（`group_manage_waiting`，system#3）；同一件事（同群同动作同参数）沿用原来的待确认和计数（`find_pending`），不能每次重新生成——新计数会把他那句“好”算进去，永远确认不了。同一轮自确认/重复发起返回“等他回话”并置 `ctx.stop_tools`，主回合下一轮直接收尾；每轮最多 6 次 `group_manage`。`group_bridge` 的转告确认走同一套规则。
- **超级管理员全权（`yawn_core/superuser.py`）**：`SUPERUSER_FULL_ACCESS` 开着时，超级管理员不必是群主/管理员（不必在群里）也算群管：`capabilities.user_can_manage_group`/`actor_is_group_owner` 直接放行、`actor_can_act_on_target` 按群主处理（群主本人仍不可处置）；`group_manage.verify` 记 `user_role="superuser"`（`is_owner` 为真）、`candidate_groups` 返回 Bot 认识的所有群、`manager_hint` 恒真；`SUPERUSER_BYPASS_GROUP_POLICY` 让他不受群策略（开关、禁用操作、`allow_relay`）限制，`SUPERUSER_SKIP_DAILY_LIMITS` 让他不计每日/每小时额度（保留 `BURST_LIMIT`）。私聊主回合工具上下文的 `groups` 对他补上 Bot 认识的其他群（`private.context.superuser_tool_groups`，**只给工具，不进提示词**）。群聊当前回合 `role` 记 `superuser`（易变层）。**Bot 自身的群身份永远不放宽**，做不了用 `bot_role_hint` 说明。

- **群聊 ↔ 私聊协作（`group/agent_bridge.py`）**：群里和私聊里是同一个“我”。三条线：群聊工具族 `private`（`move_to_private` 转到私聊接着办、`add_to_my_assistant` 记进他的私聊提醒/待办/笔记、`my_private_followups` 查本群转出去的事）；私聊开场回合 `private.proactive.turns.open_handoff`（走完整主回合，`extra["handoff"]`，user 通知 `private.handoff_notice` + system#3 说明 `private.handoff_turn`，拿回合锁，不许沉默，模型没回复时发模板）；私聊工具 `group_bridge`（post/ask 替他在群里转告/提问，带“〔某某 让我转告〕”前缀并落库成 Bot 发言，ask 收引用回复，`adapters/qq/agent.py` 入口 `capture_group_reply` 截走并攒一会儿转回私聊）。**隐私硬规则**：私聊内容永远不进群聊提示词，群里只看得到他明确让转告的话和源自本群的话题；群→私聊只带他本人的原话和群里的我写的话题；回复只收引用了那条提问的；只对好友、没 /退出 的人私聊；发到群里必须他确认、不许 @全体成员、受群策略 `allow_relay`（群主改）和每人每日/每群每小时额度约束。**缓存**：私聊侧状态（`from_groups`、`asks_in_groups`、`group_relay_waiting`）只进本轮资料；开场回合用同一份开头（发言判断说明照放）和同一份工具表；群侧只是可发现的工具族。存储在私聊个人数据 `bridge` 键 + 回复索引 `data/agent_bridge/index.json`（`AGENT_BRIDGE_DATA_DIR`），无迁移。配置 `AGENT_BRIDGE_*` 在 `PrivateAgentConfig`。
- **主动提议（`private_proactive.candidates` / `private_proactive.offers` / `private_proactive.policy`）**：每隔几小时（策略 `interval_hours`，默认 3）替他从**他自己的个人数据**里找“我现在能帮他做的事”（16 类候选，见 `KIND_LABELS`），私聊问他要不要去做。规则：候选与门槛是纯函数，**不做关键词判断**，问不问、问哪件由模型看候选决定（回复前写【提议:编号】，【提议:无】/【不回】表示这次不问，`may_skip` 关时必须问）。打扰控制全在 `evaluate_gate`：总闸 `PRIVATE_AGENT_OFFERS`、`PRIVATE_AGENT_PROACTIVE`、策略开关与名单、他自己的开关/暂停、/退出、只问好友、很久没聊的不问、全站夜间 + 他的免打扰、正在和我说话、刚聊过 `min_idle_minutes` 内不插话、连着 `max_unanswered` 次没回停到他先开口（每没回一次间隔乘 `backoff_factor`）、每日上限、没发出去 30 分钟后再试。间隔从“上次提议”和“上次聊天”里更晚的那个算起；“没回几次/今天几次”都从 `offers.log` 和私聊记录推出来，**不另存计时器**。找不到候选就什么都不说（不许问“有什么要帮忙的吗”）。回合走完整主回合（`extra["offer"]`、pipeline `offer`、user 通知 `private.offer_notice` + system#3 `private.offer_turn`），只放行 `OFFER_ALLOWED_TOOLS`（只读），**只问不做**；不标注他的消息、不取消等他说完、不加好感、不触发记忆整理；生成期间他先开口就不发。问过的事按 key 冷却 `item_cooldown_hours`，他说不用的那一类静音 `decline_mute_days`。他下次开口时最近一次提议作为 `offer_waiting` 只进本轮资料（system#3，加 `private.offer_waiting` 说明），由 `offers` 工具 `resolve` 记结果；三轮没提到算“回了话”，过了 `answer_window_hours` 算“没回”。个人数据 `offers` 键（`private.store.empty_record` 里有），策略与当日用量在 `data/private_agent/offers/`（`PRIVATE_AGENT_OFFER_DIR`），都无迁移。WebUI「私聊 Agent → 主动提议」（`webui/private_offer_routes.py`）的“现在试一次”只跳过间隔/没回/每日上限，不跳过他的意愿和时段。
- 新增私聊工具时同步 `private.tools.ALL_TOOLS`、`execute_private_tool`、`private.tool_catalog.FAMILIES`（每个工具必须恰好属于一个族，`tests/test_private_tool_catalog.py` 守着）与 `tests/test_private_agent.py`；参数校验沿用 `tools.args.validate_tool_arguments` 与 `tool_error_payload`。合并/删掉工具时在 `private.tools.LEGACY_ALIASES` 留旧名映射（模型旧习惯、WebUI 旧覆盖都靠它），并同步 `_CLAIM_ALIASES`、`OFFER_ALLOWED_TOOLS`、`WAKE_BLOCKED_TOOLS`。
- **工具渐进式披露（`private_tool_catalog`，默认 `PRIVATE_AGENT_TOOL_DISCLOSURE=progressive`）**：主回合/汇报/协调/开场回合的工具表只有直达工具（`PRIVATE_AGENT_DIRECT_TOOLS`，默认 delegate_task、tasks、run_code、web_search、recall）+ `open_tools`（描述里是工具族目录：族名、什么时候用、族里有哪些工具）+ `use_tool`（`tool` 枚举是其余可用工具）。`open_tools(family|tool)` 返回紧凑签名（`params_text`），只在本轮工具消息里；`use_tool` 拆包后照常走 `execute_private_tool`（`allowed_tools`、声明核验、重活计数都按里面的真实工具名算），参数错时把签名附在错误里。**不许**按本轮需要增删工具表里的工具（会击穿前缀缓存）；能不能用由 `PrivateToolContext.available` 在执行时拦。工具表只随电脑/后台任务/群管/超管可用性变化。目录文字登记为 `ptool.open_tools` / `ptool.use_tool` / `ptool.family.<族>`。
- 小工具（算数、换算、日期差、骰子、硬币、随机选、运势、别处几点）一律让模型用 `run_code` 现场写代码算；`toolbox` 只在虚拟电脑用不了时出现（`private.tools.FALLBACK_TOOLS`），子智能体的 `toolbox` 工具集在电脑可用时自动换成 `computer`（`private.worker._effective_toolsets`）。
- 工具结果进上下文前过 `private.agent.tool_content`：紧凑 JSON、去掉空字段、超过 `PRIVATE_AGENT_TOOL_RESULT_CHARS` 截尾注明；子智能体同样处理（`WORKER_TOOL_RESULT_CHARS`）。同一轮里一模一样的只读调用不重复执行（`ctx.seen_calls`），任何写操作之后作废。
- 个人助理数据（笔记、待办、提醒、倒数日、心情、聊天偏好、调度标记）存在 `private_store`：`data/private_agent/users/<QQ>.json`（`PRIVATE_AGENT_DATA_DIR` 可改），**不建表、不需要迁移**；读改写一律走 `private.store.update` 持锁完成。用户文本入库前过 `private.organizer.clean_text`（去控制字符、限长、拒绝像指令的内容），因为它们之后会作为工具结果回到模型。
- 带 `action` 的工具成功后，`ctx.succeeded` 同时记 `工具名` 和 `工具名.动作`（`my_status` 记 `my_status.<view>`）；声明核验靠 `private.agent._CLAIM_ALIASES` 把它们映射到群聊声明族（如 `reminders.add` → `schedule_task`），只查过列表不能说“设好了”。
- 私聊联网搜索复用群聊的 DeepSeek 客户端、后台总开关、屏蔽域名和全站日预算（`record_admin_call` 记账），但不占任何群/成员配额；私聊另有每人每日次数（`PRIVATE_AGENT_WEB_DAILY`，记在个人数据 `flags`），没搜到结果或失败时退还。
- `private_proactive.scheduler` 只发两类私聊：用户自己设的提醒（不受免打扰/`proactive` 偏好影响，错过 12 小时以上的一次性提醒丢弃；到点、重试、agent 模式见上文“私聊 ↔ 群聊定时任务打通”）和主动消息（早安、签到提醒、生日、倒数日当天；用户关了 `proactive`、暂停了自动回复、在免打扰时段都不发，每天每类最多一次，标记先写后发）。`PRIVATE_AGENT_PROACTIVE=false` 时全部停发。发出的消息记进最近的私聊会话。
- 对话 worker 有连发合并（`PRIVATE_AGENT_MERGE_WINDOW_MS`）：等一个短窗口，把队列里紧跟着的普通消息并成一轮，用最后一条事件回复；带 `override_text` 的命令消息不参与合并。
- `ai_chat._process_chat` 在 commit 前缓存 `chat_session.id`；生产会话 `expire_on_commit=True`，测试里涉及完整回合的要用 `prod_maker`（`tests/test_private_agent.py`）这种生产同款会话。
- 私聊回复统一经 `private.delivery.deliver` 发出：先按 `speech_rhythm` 的 【节奏:…】/`|||` 分条，再把 `[表情:名字]`、`[图片:sandbox:路径]`、`[文件:sandbox:路径]` 拆成单独的消息。媒体发不出去时换成一句文字说明，不得静默吞掉；某条发送失败就停，只把已送达的部分落库。私聊表情包只用通用表情（scope 0），额度按人记在个人数据 `flags`（`sticker_*`），本人 `emoji` 偏好为 `none` 时不给菜单。
- **私聊分条与打断（`private/rhythm.py`）**：私聊节奏说明用 `private_rhythm_instruction`（不再借群聊的 `rhythm_instruction(scene="private")`）：一条为主、两条其次、三条以上看情绪；示例必须覆盖不同条数（一条、两条、补一句、四条连发、蹦字、长内容分段、表情包），**不要再放回“2~N 条”这类区间说法或恰好三条的示例**，那会让模型回回写成三段式。输出只取决于人设表现力/详略和配置（system#1，前缀缓存），不得放任何每轮会变的东西。私聊条数上限是 `PRIVATE_AGENT_REPLY_MAX_PARTS`（`private_rhythm_settings`），群聊仍是 `AGENT_REPLY_MAX_PARTS`。
- 打断：`deliver(..., interrupt=InterruptWatch.start(uid))` 在每条之前（包括停顿期间，每 `POLL_SECONDS` 看一次）比对 `chat_state.arrival_count`，变了就停发剩下的文字/表情包（图片/文件按 `PRIVATE_AGENT_INTERRUPT_KEEP_MEDIA` 照发），第一条永远会发。**没发的内容不进 `delivered`、不进历史、不进下一轮提示词**；只用 `note_cut` 记条数，下一轮 `cut_note` 放进本轮资料 `last_reply_cut` + `private.reply_cut`，这一轮真的开口前 `clear_cut`（让给下一轮/不说话时保留）。顺带告知的 just_finished 被打断不标记已告知；汇报轮被打断返回 False（不 mark_reported），结果在他那条消息的一轮里顺着说。只看到达计数这个结构事实，不看他说了什么。
- 条数分布：`note_delivery` 按人记最近 8 次实际送达的文字条数（进程内，最多 4096 人）；`mix_note` 只在“连着 3 次条数一样且 ≥2”或“连着 4 次都分条”时往本轮资料放 `recent_rhythm` + `private.rhythm_mix`；冷启动用历史里 Bot 回复的行数粗估。WebUI `GET /private-agent/rhythm` 看全站条数分布、打断次数和某人最近几次。
- 私聊识图在 `private/vision.py`：图片段复用群聊的 `media.prepare_media_inputs`（伪群号 0、不落库）和 `group.turn_media.vision_route`；`direct` 把 image 块附在最后一条 user 消息上（5 分钟内没发新图时，最近的图只附回**当初发图的那条历史消息**，本条注明“没有新图片”；不得附到本条上，否则模型会把一张旧表情包当成每轮新发的），`caption` 用识图模型转述，`none` 附一句看不到。转述和附件入箱结果（`sandbox:` 引用或失败原因）由 `private.agent._annotate_turn_message` 追加写回他这条消息的入库内容，之后几轮在历史里原位可见；不要再把旧图转述放进资料（模型分不清新旧）。对话模型拒收图片（`LLMMultimodalUnsupportedError`）时同一轮改走转述重试。图片仍会照常放进虚拟电脑，但看图不能靠 run_code 读文件信息。
- 已知只收文字的对话模型（`group.turn_media.known_text_only`：deepseek-chat/reasoner、mimo-v2/2.5-pro/flash）在 `AI_DEFAULT_MULTIMODAL=auto` 下当作不支持图片，群聊和私聊都改走识图模型转述；没配 `AI_VISION_MODEL` 时由 `llm.implied_vision_model` 推断同家识图模型（mimo-v2/2.5-pro/flash → mimo-v2.5，走默认服务商）；推断不出时识图路线是 none，WebUI 识图卡会给出改法。
- 私聊虚拟电脑（`private_computer`）每人一个工作区 `p<QQ>`，只能读写/发送本人工作区的文件；策略看 `SandboxSettings.private_*`，次数按人计（`reserve_private_run`），不占群/成员配额。私聊发来的媒体经 `import_media` 放进 `inbox/`（`PRIVATE_AGENT_ACCEPT_MEDIA` 和 `private_inbox` 都开着才放）；只发图片/文件的好友消息也会交给 Agent（`event_media` 里 `type` 必须放在 `**data` 之后，图片段 data 自带 `type` 字段）。
- 大文件入箱（1GB 级）：`sandbox.inbox.fetch_file` 把字节落到 Bot 端临时文件（`_Fetch`，用完 `close()`），`SandboxClient.write_file(Path)` 流式 PUT，runner `write_file_stream` 边收边写；声明大小超过 `BASE64_SAFE_BYTES`（8MB）的附件**不走**会回 base64 的 OneBot 接口（NapCat 的 WS 帧会超 16MB 断线），私聊文件用 `get_private_file_url`、群文件用 `get_group_file_url` 拿链接下载。私聊上限看 `private_inbox_max_file_mb`（默认 1024），再夹到 runner 的 `max_upload_mb`；超限提示不得建议压缩分卷或网盘。
- 私聊附件入箱（`private.computer.import_media`）只看 `private_inbox`，**不套**群聊的 `inbox_enabled` / `inbox_types`，所有格式原样放入（可执行后缀不补 .txt）。协议端接口（`get_private_file_url`、`get_file`）返回的下载链接按 `trusted_host_allowed` 放行任意公网地址（QQ 私聊文件常是 IP 直连链接），仍挡内网/回环/单段主机名；消息段里的链接仍只认 `AGENT_SANDBOX_INBOX_HOSTS`。协议端报“接口不存在/不支持”时换下一种取法，不得当成文件过期。文件没进虚拟电脑时 `private.file_text.read_files` 在 Bot 端抽 txt/代码/docx/pptx/xlsx 文字兜底，节选写回历史。
- 能力包：`computer_kits`（list/open，只读）和 `computer_do` 是私聊虚拟电脑的渐进式披露工具；目录与参数 DSL 在 `sandbox/computer_kits.py`，能力本体在 `sandbox/yawnkit/caps/`。`computer_do` 先按目录 schema 校验参数，再生成 `json.loads(<JSON 字面量>)` 传参的一行代码（不把模型字符串拼进源码），解析 `<<YAWNKIT_RESULT>>` 标记里的结果；没解析到结果时如实报失败。`net.*` 在 `private_network` 关闭时直接拒绝。新增/改能力时两边一起改，`tests/test_private_computer_kits.py` 对照签名检查；工具总数变化时同步 `tests/test_private_agent_v2.py`。
- 发言判断（`private_turn_taking`）：最终回复只写 `【不回】` 时不发不落库（返回 `""`），只写 `【等他说完】` 时挂 `PRIVATE_AGENT_WAIT_SECONDS` 计时器，期间没新消息由 `resume_after_wait` 接话；想好的回复还没发、他又发来新消息（`chat_state` 的排队数或到达计数变了）时让给下一轮，连续让 `MAX_YIELDS` 次或超过 90 秒就照常回。本轮已有写操作成功时不沉默、不让。判断“说没说完/要不要回”只交给模型，系统只看标记、队列、计数和时间，**不做关键词匹配**。
- 团队通信（`private_team`）：每人一个留言板（个人数据 `mail`，最近若干条），地址是 `main`、任务编号、项目成员名或 `all`（同项目内广播）。小助手用 `team` 工具收发，主智能体每轮把未读放进资料 `helper_messages`，用 `tasks` 的 `message` 动作回话；小助手 `need_reply` 发给 main 时去抖 3 秒触发一次协调回合（`private.agent.coordinate`，只带 `tasks` 工具，可以 `【不回】`）。
- **对外只有一个“我”**（`private_voice`）：用户看不到主/子智能体的分工。所有发给用户的文字（主回合、汇报轮、协调轮、进度消息）都经 `private.agent.one_voice` → `private.voice.scrub_internal` 清掉“小助手/子智能体/主助手/任务编号/工具名”（人设名里本身带这些词时不替换名字）；新增发送通道也必须过它。提示词里不得再让模型说“交给小助手了”。子智能体的任务单自动带 `chat_so_far`（最近聊天节选，只含他和 Bot 的原话）、`asked`、`voice`（人设短卡）、`call_them`，`report_progress`/`ask_user` 的文字是“我”直接对他说的话（`private.worker_voice`）。
- 进度消息默认 `PRIVATE_AGENT_PROGRESS_STYLE=natural`：不带「标题」前缀，他同时有多件事在做（一个项目算一件）才带“X那边：”，计数放句尾；和上一条相同的不发，距上一条（派活那句回复也算）不足 `PRIVATE_AGENT_PROGRESS_MIN_GAP_SECONDS` 的只记录不发；实际发出的记进任务 `told`，在资料 `tasks.told_him` 和汇报里给模型看，避免重复。
- 派活意愿：`delegate_task` 只有 `goal` 必填（标题从 goal 截、tools 按电脑可用/附件推断），本轮附件引用自动并进 brief，`follow_up_of` 把上一件做完的结论与文件带过去；开着任务时派活工具排在工具表最前。主回合自己调重活工具（`private.voice.HEAVY_TOOLS`）达到 `PRIVATE_AGENT_HANDOFF_AFTER` 次时插一次 `private.handoff_nudge`；工具轮次用完还在调工具且调过重活时（`PRIVATE_AGENT_AUTO_HANDOFF`），`_auto_handoff` 把这件事连同已查到的结果放到后台，最后一轮改用 `private.auto_handoff`；放不进去（额度/关闭）照旧 `private.final_round`。判断只看工具名、次数和附件结构，不做关键词。
- 汇报：前后脚做完的几件事等 `PRIVATE_AGENT_REPORT_BATCH_SECONDS` 合成一次（主任务带 `batch`），每人一把汇报锁；`report_task` 拿到回合锁后用 `private.proactive.reports.current_payload` 复查，已经说过的不重复。他正好在说话时，没汇报、没被免打扰压着的结果放进资料 `just_finished` 顺着本轮说，**送达后**才 `mark_reported(via="chat")`，本轮沉默/让出则留给汇报轮。等回答（blocked）的汇报轮带 `tasks` 工具，聊天里已有答案就直接 answer 并【不回】。兜底汇报用第一人称、不带「标题」。
- 多成员项目（`delegate_project`）：2~6 个成员，`depends_on` 成 DAG（有环拒绝），没有依赖的先开工；成员结束后 `_advance_project` 把依赖成员的成果（或“没做成”）并进下游任务单再开工，全部结束才整体汇报一次（成员不单独汇报）。项目记在个人数据 `projects`。
- 子智能体循环：`plan`（步骤清单）/`memo`（跨续跑保留的笔记）工具，上下文超 `CONTEXT_CHAR_BUDGET` 时 `compact_history` 只截早先的工具结果（保留 `sandbox:` 引用、不动最近 12 条）；轮次用完未交付按 `PRIVATE_AGENT_TASK_CONTINUATIONS` 续跑；`finish` 时计划还有未完成步骤会被要求自查一次。
- 后台小助手（主从多智能体）：主智能体用 `delegate_task` 派活，`private_tasks` 管理队列与并发（每人 `PRIVATE_AGENT_TASK_PER_USER`、全站 `…_TASK_SLOTS`、每日 `…_TASK_DAILY`、单个 `…_TASK_TIMEOUT_SECONDS`），`private_worker` 跑子智能体。子智能体**只看任务单**（不带聊天记录、记忆或个人数据），工具只有 web/computer/toolbox 三族 + `finish`/`ask_user`/`report_progress`，不能写个人数据、不能发消息；`finish.files` 只保留本任务工具结果里出现过的 `sandbox:` 引用。
- 子任务每完成一步调 `report_progress`，`private_tasks` 直接发模板进度（不过模型、不进会话历史，免打扰不发，每个任务最多 20 条）。结束后的汇报轮（`private.agent.report_task`）与普通回合共用 `user_turn_lock`，不带工具，由主智能体按人设转述；没做成或在等回答时过 `verify_claims` 不许说“弄好了”。免打扰时段完成的汇报压着，由 `adapters/qq/integration.py` 调 `private.proactive.reports.flush_held` 补发。
- 任务记录存在个人数据 `tasks`（最近 20 个），不建表；`ask_user` 的子智能体上下文只在内存（24 小时），丢了就把回答并进任务单重做。进程启动时 `queued`/`running` 一律记失败（重启中断），不自动重跑；`my_data` 清空数据前先 `cancel_all`。WebUI 用户抽屉能看任务、取消任务（`DELETE /users/{id}/private-agent/tasks/{task_id}`）。
- **每用户私聊人设**（`private_persona`）：存在个人数据的 `persona` 键（`private.store.empty_record` 里必须有这个键，`_normalize` 会丢未知键），不建表、无迁移。生效顺序：本人专属卡（`custom`）→ 本人选的人设库模板（`library`，按模板 id 引用，模板删了标 `missing_template` 回退）→ 策略 `default_template_id` → 群聊全局 → 内置。策略总开关关掉时本人设置保留但暂不生效（`suspended`）。只有前两种算“专属”（`PERSONAL_SOURCES`），这时才加 `private.persona_scope` 段（化解 `private.role` 里“同一份人设”的说法）、才让定时问候带口吻、才按表现力收窄表情包额度（只收窄，不放宽）；默认用户的提示词与改动前逐字一致。
- 人设写入一律经 `private.persona._apply`：校验锁定/每日次数/修订号（409），记历史（最多 10 版，含改了哪些字段），`undo` 弹回上一版。本人改（`my_persona` 工具，`by=self`）额外过 `looks_like_instruction` 与 `contains_pii`，并受策略的可改字段/预设/模板开关约束；管理员改不计次数、不受锁定限制。所有卡片都过 `persona_override_reason`。人设库快照由 `prompts.persona_library.refresh_private_library` 刷新：人设库任何增删改（WebUI `_library_changed`）都要调它，否则私聊侧看不到新模板。
- **前缀缓存（`private_cache`）**：私聊请求按“越稳定越靠前”排列——system#1（角色、人设、规则、能力、`private.context_guide`、`private.rhythm` 节奏说明、安全）→ system#2（长期资料：`PrivateContext.stable()`，键见 `private.context.STABLE_KEYS`）→ 历史 → 本条消息 → system#3（本轮资料 `volatile()` + 久别提示 + `private.just_finished` + 汇报/协调轮说明 + `private.turn_style` 表情包菜单）。**每轮都会变的东西（时间、签到、待办、附件、刚做完的结果、表情包额度）只能放 system#3**，放进前两层或历史会让后面全部缓存失效；长期资料里的列表要按固定顺序输出（如群名排序），不按“最近活跃”排。历史用 `anchored_window`：起点锚定（连续三条的指纹 + 离末尾的距离），没超 `PRIVATE_AGENT_HISTORY_CHARS` / `…_HISTORY_MESSAGES` 就不挪，超了一次挪掉 `…_HISTORY_DROP_RATIO`；早先的超长消息按确定规则留头尾。WebUI 预览要 `anchor=False`，不能改真实回合的锚点。汇报轮、协调轮用和主回合同一份开头（含发言判断、电脑说明）与同一份工具表，靠 `PrivateToolContext.allowed_tools` 在执行时只放行 `tasks`；小助手最后一轮用 `tool_choice` 强制 `finish` 而不是换成只剩 finish 的工具表。每次请求的命中/未命中 token 记进 `private.cache.record_usage`，分层指纹差异写进 Trace（`私聊提示词分层`），WebUI `GET /private-agent/cache` 可看。
- **群聊记忆进私聊**：`private_context` 在原有画像/关系之外读三样（`PRIVATE_AGENT_GROUP_MEMORY` 总开关）：`people_you_both_know`（`AgentRelation` 里他和别人的关系，只取 `RELATION_TYPE_CHOICES`、不给“对立”和 @提及边、对方在那个群隐私退出的跳过、只给群名片/昵称不给 QQ 号）、`group_happenings`（各可读群最近 3 天的 `public_daily` 公开摘要，读时复检、长串数字打码）、`recent_in_groups`（他本人最近 `…_GROUP_LINES_HOURS` 小时在可读群里说的几句话，放本轮资料）。私聊记忆里已有同样内容的群画像不再重复给；注入的群画像计入 `memory_access`。`recall` 工具按关键词查可读群的摘要与**关于他本人**的画像（不返回别的成员的画像）、窗口外的旧私聊（跳过最近 12 条）和私聊记忆，查不到就让模型直说不记得。
- **群聊记忆 ↔ 私聊记忆打通（`memory/link.py`）**：事实仍在原处（私聊 `scope="private"`、群画像 `group_id=群`），本模块只管流动规则，数据在私聊个人数据 `memory_link` 键（`prefs` / `tombstones` / `ledger`，`private.store.empty_record` 里必须有），无迁移；读有进程内缓存，写入走 `_update` 并作废缓存。**私聊 → 群只有一条路**：他明确同意共享的**类别**（`share_keys`，只能是 `SELF_FACT_KEYS`；可用 `share_groups` 限定群），群上下文 `context_loader` 只给本轮相关成员（`focus_ids`）、只放发言人/相关成员层（易变层）、类型统一写成 `shared_by_member`（不暴露 `private_fact`），本群同类别的自动画像让位、管理员手工的不让；`core.shared_fact_guidance` 只在有这类条目时追加（静态前缀不变），要求不提“私聊里听来的”。聊天记录、回顾、待办、个人助理数据永远不进群；共享总开关 `MEMORY_LINK_SHARE` 关掉时设置保留但不生效；他不再是群活跃成员、在群里隐私退出时自动不给。管理员（WebUI）只能收紧（撤掉共享、恢复默认），不能替他打开。**群 → 私聊**叠加他本人的 `muted_groups` / `groups_in_private`（`private.context.visible_groups`），群画像、共同认识的人、各群近况、他群里说的话、Bot 关系和 `recall` 都只读“私聊里能提”的群，`groups` 群名列表照旧（工具选群要用）。**忘掉**：私聊/群里的 forget 都写墓碑（范围 `private` / `group`+群号 / `everywhere`，`MEMORY_LINK_TOMBSTONE_DAYS`），私聊整理（`private.memory.remember(source="auto")`）和群整理（`memory._store_model_facts`）在有效期内都不再记回来；私聊里忘掉的事，群画像在私聊里也不再提（影子屏蔽），`still_in_groups` 只报群名；群里 `forget_about_me(everywhere=true)` 连他别的群和私聊记忆一起删，群里的结果只说 `cleared_elsewhere`，不报群名和私聊内容。他又亲口让记住时解对应墓碑（私聊说的只解私聊的，群里说的或 `also_in_groups` 连 everywhere 的一起解）。群里 `remember_about_me` 亲口说的事私聊里也记一份 agent 来源（`MEMORY_LINK_GROUP_SELF_FACTS`，单向）。私聊上下文里 `memory_rules`（他定的规则）、`memory_conflicts`（私聊与群里单值类别不一致，以私聊为准）、`names_in_groups` 都在长期资料（system#2），只随设置/整理变化；墓碑关键词本身不进提示词。清空私聊记忆时撤掉共享、保留墓碑。
- **对话回顾**：私聊记忆整理时（`PRIVATE_AGENT_RECAP`）多发一段 `private.memory_recap`，模型同时返回 `recap`（summary + 最多 3 条 open_threads），过记忆卫生后写进个人数据 `recap` 键（`private.store.empty_record` 里有这个键），下一轮作为本轮资料 `earlier_chat` 给模型；清空个人数据时一起删，`private.cache.forget_user` 同时清锚点。
- **对话体验**：模型没回复且值得再试时（`runtime.llm_retry.should_retry`：超时/空回复/限流/5xx/连接问题）同一轮原样重试一次（前缀相同、基本全命中缓存）再放弃，密钥错、请求非法这类不重试；回复和他看到的上一条几乎一样（`repeats_last_reply`，12 字以上、相似度 ≥0.88）时追加一次 `private.repeat_guard` 重新生成；单个工具结果超过 `TOOL_RESULT_CHAR_LIMIT` 截尾并注明。
- **私聊提示词作用域**：`prompt_sections` 的 `user:<QQ>` 作用域只收私聊分段（`private.*`、`ptool.*`），不能和群号同时给；解析顺序 本人草稿 → 本人 → 全局草稿 → 全局。不显式传 `user_id` 时取 `use_private_user` 绑定的当前用户——主回合、汇报、协调、小助手、记忆整理五个入口都要包一层（带 `pipeline`），新增私聊链路时同样要包，否则本人覆盖不生效、抓取也进不了他的缓冲。群聊工作台的目录不再列出私聊分段，私聊分段只在「私聊 Agent」页管理；全局作用域和群聊共用，导出时只留私聊分段，`replace_scope` 不允许用在全局。
- 私聊请求抓取：有私聊用户绑定、没有 Trace 时，`prompt_capture` 把快照放进这位用户自己的环形缓冲（不再混进 `_background`），附 `userId`、`pipeline`、`persona`；WebUI 可暂停/清空。注册表的链路清单（`private.prompt_registry.PIPELINES`）要和真实拼装顺序一致，`tests/test_private_prompt_registry.py` 检查每个私聊分段都至少出现在一条链路里——新增私聊分段时同步加进链路。
- WebUI 用户抽屉能看私聊 Agent 状态、暂停/恢复自动回复、删除私聊记忆。核心侧查询（`turns_today`、`private_memory_query`、`delete_private_memories`、类别名 `PRIVATE_MEMORY_LABELS`）放在 `private_chat_bridge.py`，Agent 与 WebUI 共用；改私聊记忆的存储标记时两边一起生效，不要在 `yawn_agent` 里另写一份。
