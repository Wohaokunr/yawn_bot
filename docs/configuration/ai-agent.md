# AI 与 Agent 配置

AI 是可选能力。未配置 `AI_API_KEY` 时 YawnBot 仍可启动；`.env.example` 默认把 RPG/狼人杀 AI 关闭，避免首次部署因为模型端点未配置而产生大量失败日志。

## OpenAI-compatible 默认 Provider

```dotenv
AI_API_KEY=replace-with-real-key
AI_BASE_URL=https://your-openai-compatible-endpoint/v1
AI_MODEL=your-model
AI_MAX_TOKENS=1024
```

默认值由 `src/plugins/yawn_core/llm.py` 定义。Key 使用 SecretStr，不应出现在日志或版本库中。

## Responses 与 Decisions

管理台的「环境配置 → 模型档位」可以为每个生成档位选协议并测试。已有配置默认使用 Chat Completions。显式设置的轻量、识图模型各自选协议，模型留空时继承默认模型的提供商和协议。DeepSeek 专用会话仍使用它自己的 Chat 端点。

以下例子假设已有名为 `openai` 的提供商，地址为 `https://api.openai.com/v1`，密钥在提供商设置中单独填写。只需开启所用场景，改完按现有流程重启。

```dotenv
AI_DEFAULT_PROVIDER=openai
AI_MODEL=gpt-6.1-terra
AI_DEFAULT_API=responses
AI_DEFAULT_REASONING_EFFORT=none
AI_LIGHT_API=chat
AI_VISION_API=chat
AI_DECISION_PROVIDER=openai
AI_DECISION_MODEL=gpt-6-luna
AGENT_ROUTER_DECISIONS=true
AGENT_PROACTIVE_DECISIONS=true
```

- [Responses](https://developers.openai.com/api/docs/guides/migrate-to-responses) 请求设置 `store=false`。工具调用用 `call_id` 接回结果，加密推理项只在当前回合的工具循环里回放。[流式回复](https://developers.openai.com/api/docs/guides/streaming-responses) 要收到 `response.completed` 才算成功。截断的工具调用不会执行。
- [Decisions](https://developers.openai.com/api/docs/guides/decisions) 默认关闭。开启 `AGENT_ROUTER_DECISIONS` 后，工具路由用一个批次判断请求意图、图片、工具包和消息段。决策提供商只收到本条消息、结构信号、路由指令与可选目录。工具包按概率取达到 0.6 的前三个，执行前仍检查权限。决策不可用时保留按需发现工具。
- `AGENT_PROACTIVE_DECISIONS` 独立控制主动发言判断，会将本轮群上下文交给决策提供商，请先确认数据授权。选中 `wait`、`close` 或请求失败都不发正文。只有 `speak` 继续交给生成模型，生成模型仍可选择沉默。

### 按提供商使用代理池

在「环境配置 → 模型与提供商」打开目标提供商的「代理池」，保存并重启。开关按提供商 ID 生效，覆盖流式对话、非流式补全、工具和 Decisions。草稿连接测试使用当前开关和已启动的代理入口。未选中的提供商沿用原网络。只支持 HTTPS 上游，代理不可用时不会改为直连。QQ 的 DeepSeek 专用会话优先于通用路由，使用上面的对话配置前请核对 `DEEPSEEK_QQ_GROUP` 和 `DEEPSEEK_QQ_PRIVATE`。

对应的配置项是 `AI_PROXY_PROVIDERS=["openai"]` 和 `AI_PROXY_URL`。后者为代理入口，留空使用 `http://llm-proxy:7890`，有认证时请填入带凭证的 HTTP 代理地址。订阅地址只给 [独立的 Mihomo 服务](../../deploy/llm-proxy/)，不填进模型配置。按提供商的服务条款、支持地区和数据授权配置出口。

### 提示词与缓存

- 先放通用规则和人设，再组织群背景、当前成员与 Bot 的相处信息，话题、近期消息和本轮请求放在后面。内容过长时优先保留明确边界、称呼和本人资料。可在管理台的上下文检查器查看各部分占用。
- Responses 和 Decisions 使用 `prompt_cache_key`。键由任务、模型、首条固定指令和实际使用的工具定义、输出格式、推理等级或决策题目生成摘要，不拼入用户消息、附件或工具结果。命中和写入量以服务商返回的 `cached_tokens` 和 `cache_write_tokens` 为准。没有单独请求付费写入，见 [OpenAI 提示词缓存](https://developers.openai.com/api/docs/guides/prompt-caching)。
- 进程内的工具路由缓存按群、端点、模型、协议、实际指令、当前输入和可选能力区分。相同的并发请求共用一次判断，只缓存成功的解析结果，键为摘要。最多 256 条，10 分钟失效，按最近使用顺序淘汰。模型回复和私聊记忆不进入这个缓存。

## 模型档位

YawnBot 有 default / light / vision 三档：

```dotenv
AI_LIGHT_MODEL=your-light-model
AI_VISION_MODEL=your-vision-model
AI_DEFAULT_PROVIDER=default
AI_LIGHT_PROVIDER=default
AI_VISION_PROVIDER=default
AI_DEFAULT_THINKING=auto
AI_LIGHT_THINKING=disabled
AI_VISION_THINKING=disabled
AI_DEFAULT_MULTIMODAL=auto
AI_LIGHT_MULTIMODAL=auto
AI_DEFAULT_REASONING_EFFORT=auto
AI_LIGHT_REASONING_EFFORT=auto
AI_VISION_REASONING_EFFORT=auto
```

`*_THINKING` 可用 `auto / enabled / disabled`，只控制 Chat 端点的 `thinking` 扩展。`*_REASONING_EFFORT` 可用 `auto / none / minimal / low / medium / high / xhigh / max`。`auto` 省略参数，其他值在 Chat 中发为 `reasoning_effort`，在 Responses 中发为 `reasoning.effort`。实际支持等级取决于模型，见 [推理指南](https://developers.openai.com/api/docs/guides/reasoning)。Responses 只在显式选择 `none` 时转发调用方的 `temperature`。

多模态可用 `auto / supported / unsupported`。light 模型留空时继承 default。vision 留空表示没有独立视觉降级档位。对话模型是 mimo-v2/2.5 的 pro/flash 时会自动用同一服务商的 `mimo-v2.5` 识图。

已知只收文字的对话模型（deepseek-chat / deepseek-reasoner、mimo-v2/2.5 的 pro/flash）在 `AI_DEFAULT_MULTIMODAL=auto` 下不会直接收图片，群聊和私聊都先让识图模型转述再回答；如果你的端点其实支持图片，把 `AI_DEFAULT_MULTIMODAL` 设为 `supported`。

Agent 的所有模型请求（对话、主动发言、记忆整理、图片描述）都不再传 `max_tokens` 限制输出长度：推理模型常把输出预算耗在思考上，导致空回复或工具参数（例如沙箱代码）被截断。需要控制推理深浅和成本时调整推理等级；`inherit` 沿用所选档位的设置。`AI_MAX_TOKENS` 只影响私聊对话等其他功能。

## 多 Provider

```dotenv
AI_PROVIDERS=[{"id":"fast","base_url":"https://fast.example.com/v1"}]
AI_PROVIDER_API_KEYS={"fast":"replace-with-real-key"}
AI_LIGHT_PROVIDER=fast
```

Provider ID 只能使用小写字母、数字、下划线和连字符，`default` 为保留名称。一次请求不会在失败后自动切换到另一个 Provider。

## 子插件任务路由

```dotenv
AGENT_DIALOGUE_LLM_PROFILE=default
AGENT_DIALOGUE_THINKING=inherit
AGENT_PROACTIVE_LLM_PROFILE=light
AGENT_PROACTIVE_THINKING=inherit
AGENT_MEMORY_LLM_PROFILE=light
AGENT_MEMORY_THINKING=inherit
AGENT_IMAGE_LLM_PROFILE=vision
AGENT_IMAGE_THINKING=inherit
AGENT_DIALOGUE_REASONING_EFFORT=inherit
AGENT_PROACTIVE_REASONING_EFFORT=inherit
AGENT_MEMORY_REASONING_EFFORT=inherit
AGENT_IMAGE_REASONING_EFFORT=inherit
AGENT_ROUTER_ENABLED=true
AGENT_ROUTER_LLM_PROFILE=light
AGENT_ROUTER_THINKING=inherit
AGENT_ROUTER_REASONING_EFFORT=inherit

RPG_KP_LLM_PROFILE=default
RPG_KP_THINKING=inherit
RPG_NPC_ROUTER_LLM_PROFILE=light
RPG_NPC_ROUTER_THINKING=inherit
RPG_NPC_LLM_PROFILE=light
RPG_NPC_THINKING=inherit

WW_DECISION_LLM_PROFILE=default
WW_DECISION_THINKING=inherit
WW_SPEECH_LLM_PROFILE=light
WW_SPEECH_THINKING=inherit
```

Profile 可用 `default / light / vision`；任务级 thinking 可用 `inherit / auto / enabled / disabled`。

### 工具路由与不 @ 触发

`agent_router` 是一个很便宜的判断：每个对话回合把**只有当前这条消息**（外加“是不是回复、带没带图、有没有 @ 别人”三个布尔值）交给轻量模型，让它说出这条消息要不要 Bot 做事、第一步需要哪些工具包。它看不到群聊历史、成员资料和记忆。结论只决定第一轮先装哪些工具（最多两包，第三包作为提示），权限、白名单和沙箱开放范围照常逐一校验；路由失败时退回 `discover_tools` 渐进发现，不会按关键词去猜。

同一个判断也用于不 @ 的触发（需要群里开着「唤醒词」）：

- 消息里直接叫了人设名或 Bot 昵称，并且路由认为是在请 Bot 做事；
- 3 分钟内刚明确找过 Bot 的成员，没有 @ 别人、没有回复别人，接着提了一个需要工具的请求。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AGENT_ROUTER_ENABLED` | `true` | 关闭后只靠 `discover_tools`，也没有不 @ 的隐式触发 |
| `AGENT_IMPLICIT_TRIGGER` | 开 | 设为 `off` 只关掉隐式触发，保留工具预装 |
| `AGENT_AI_WAIT_NOTICE_MODE` | `reaction` | 回合较慢时先给触发消息贴 👀；`text` 改为发一句话，`off` 关闭 |
| `AGENT_AI_WAIT_NOTICE_DELAY` | `6` | 多少秒后给出第一次反馈 |
| `AGENT_AI_WAIT_NOTICE_LONG_DELAY` | `25` | 已经贴过表情、沙箱还在跑时，多少秒后补一句进度 |

### 发言节奏（分条发送）

节奏本身就在表达心情，所以由模型自己选：大多数回复一条就够，有自然停顿（先反应再说事、说完补一句）才分两条，激动时短句连发，搞怪时一个字一个字往外蹦。提示词里的示例覆盖一条、两条、补一句、四条连发、蹦字、长内容分段、表情包，不写“2~3 条”这类区间，也没有恰好三条的示例，避免模型回回写成三段式；Bot 在某个群连着几次条数一样或每次都分条时，发言策略里还会提醒一句（`AGENT_REPLY_MIX_HINT`）。

- 正文里用 `|||` 把要分开发的部分隔开，每部分就是一条 QQ 消息；
- 开头可写 `【节奏:整段】`、`【节奏:分条】`、`【节奏:连发】`、`【节奏:蹦字】` 指定节奏，标签发送前会剥掉；
- `send_message` 工具同样支持 text 里的 `|||`，也可以直接传 `rhythm`（`block/split/burst/pop`）。

发送层按节奏决定每条之前停多久：分条像正常打字（约 1~4.5 秒，按下一条字数算），连发几乎不停（0.35~1.4 秒），蹦字最快（0.2~0.75 秒）；Bot 当前情绪会微调快慢（愉快/恼火更快，关切/谨慎更慢），人设表现力高的更快更碎。只有第一条带自动引用，第一条之后不再检查触发过期（已经开口就把话说完）。

几条保护：

- 代码块、列表、表格整条发，不兜底拆；复杂问题和短回应（ping/确认/收尾）不兜底拆；
- 发送期间群里有人在排队找 Bot，剩下的几条合成一条立刻发完，信息不丢、也不让下一位干等；
- 任何一条发送失败或回执不确定就停下，不再刷后面的；没发出去的条目的临时文件会清理；
- 每条单独写进消息历史（有自己的 message_id，撤回、引用都对得上），去重与撞重按整句判断；
- WebUI「调试」里调用真实模型后，会显示“发送节奏预览”：拆成几条、每条前停多久。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AGENT_REPLY_SPLIT` | `auto` | `auto` 模型标了就拆、没标时按段落/换行/句子保守兜底；`marked` 只按模型标记拆；`off` 一律一条发完 |
| `AGENT_REPLY_MAX_PARTS` | `4` | “分条”节奏最多几条（1–4）；连发最多 5 条、蹦字最多 8 条。以前默认 3，模型写的四条会被并成三条 |
| `AGENT_REPLY_MIX_HINT` | `true` | Bot 在某个群最近几次回复条数一模一样（如连着三次三条）或每次都分条时，在发言策略里提醒它“这次按内容来，一条也行” |
| `AGENT_REPLY_PACE` | `1.0` | 停顿倍率，`0` 为不停顿连发，最大 3 |
| `AGENT_REPLY_MAX_SPREAD_SECONDS` | `10` | 一次分条里停顿总和上限（0–30 秒），超出就把剩下的合成一条 |

## 群洞悉与个人记忆

统计口径、论文依据和扩展入口见[群洞悉的证据、统计和扩展](../group-insights.md)。成员关系按成员对统计，原生提及保留方向，Bot 与成员的互动单独计算。待复核会合并低置信和长期未更新的记录，不会自动删除。

群洞悉把群背景、Bot 在群里的位置、常来往的成员和成员间关系放在一起。Bot 的位置来自本群直接互动、相互接话、活跃天数及近两周的往来。证据不足时不作推断。一个群有多个 Bot 时各算各的。关系图里的 Bot 连线用来查看相处情况，成员间关系仍可单独编辑和统计。

管理员可以从成员详情打开画像、相处方式和共同经历。只读访客看不到管理端的私密详情。私聊里同一个人的称呼、资料、相处边界按人归在一起，来自不同群的群名片、共同熟人、群近况和 Bot 的位置仍带着各自的群背景。遵循成员退出、群屏蔽、遗忘和资料可见范围，见[群聊与私聊记忆打通](#群聊记忆--私聊记忆打通)。

### QQ 与 Telegram 绑定

源码部署先备份数据库，在仓库根目录更新依赖、迁移到最新版本，再重启服务。迁移 `ab74c1629f83` 新增平台账号关联表，不改写历史画像。Docker 的迁移步骤见[核心配置](core.md)。

```bash
uv sync --locked
uv run nb orm upgrade heads
```

- 用 `YAWN_PLATFORMS=both` 让同一进程处理两端私聊，保持 `MEMORY_LINK_ENABLED=true`。两端都要有 `ai_chat` 权限，QQ 使用好友私聊。Telegram 用户需先向登记的 Bot 发送 `/start`。
- 按[私聊试点](telegram-private-pilot.md)在进程环境设置 `YAWN_TELEGRAM_PRIVATE_PILOT=1`、精确的 `YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT` 和 `YAWN_TELEGRAM_PRIVATE_PILOT_MEMORY_ROOT`。目录必须已存在、使用绝对路径且仅服务可写。只绑定个人资料无需开启群转告或群记忆整理。

1. 在任一端私聊发 `/绑定账号`。验证码只在本人的两个私聊中使用。
2. 五分钟内，在另一平台的私聊输入收到的 `/绑定账号 ybm_…`，核对发起账号尾号。
3. 回到最初的私聊，输入第二端给出的 `/确认绑定 ybm_…`。确认成功后才开始共享。验证码一次有效，进程只保留摘要，重启需要重新申请。
4. 在一端说“记住我的爱好：素描”，在另一端问“你记得我的爱好吗”。Telegram 也可直接查 `/查我的记忆 私聊 全部`。
5. 两端均可发 `/绑定状态` 或 `/解除绑定`。权限撤销会暂停读取，解除绑定后各自保留原记录。可用同一命令取消未完成的绑定。已发消息不会撤回。

每个平台只能关联一个已验证账号。相同数字 ID 不会自动关联。只共享本人明确让 Agent 记住的昵称、称呼、爱好、喜好、讨厌的事、技能和近况。列表合并去重，单值优先保留受保护的本地手工资料，其他以最近的本人更正为准。共享资料按需读取，不复制到对方的记录中。网页仍只管理当前账号的原记录。

**从任一端要求 Agent 忘记都会删除匹配的共享资料。** Telegram 可先用 `/预览忘记 私聊 关键词` 核对范围，回复 Bot 的预览发送 `/确认忘记` 或 `/取消忘记`。绑定不会共享聊天记录、管理员权限、群关系、命令便签、附件、授权原文、登录方式或资产，也不会自动把共享值带进群聊。

## Agent 媒体与文件

```dotenv
AGENT_MEDIA_CACHE_TTL=86400
AGENT_MEDIA_CACHE_DIR=data/agent_media
AGENT_MEDIA_ALLOWED_HOSTS=gchat.qpic.cn,multimedia.nt.qq.com.cn,*.qpic.cn
AGENT_MEDIA_HTTP_FALLBACK=true
AGENT_MEDIA_URL_PASSTHROUGH=true
AGENT_IMAGE_AUTO_CAPTION=triggered
AGENT_REMOTE_MEDIA_ENABLED=true
AGENT_REMOTE_MEDIA_TTL_DAYS=7
AGENT_REMOTE_MEDIA_MAX_BYTES=67108864
AGENT_REMOTE_MEDIA_PROVIDER=auto

AGENT_FILE_ROOT=data/agent_files
AGENT_FILE_ALLOWED_HOSTS=
AGENT_OPTIONAL_MESSAGE_SEGMENTS=
AGENT_SHARE_ALLOWED_HOSTS=
AGENT_RECEIVED_MEDIA_REUSE=deny
AGENT_DEBUG_LOG=false
AGENT_TRACE_PROMPT_CAPTURE=full
AGENT_PROMPT_OVERRIDES_PATH=
```

- `AGENT_MEDIA_ALLOWED_HOSTS` 默认允许 `gchat.qpic.cn`、`multimedia.nt.qq.com.cn` 和 `*.qpic.cn`（`*.` 开头匹配子域名）；显式置空时，群图片不会被 Agent 主动下载用于视觉理解。
- 识图取图顺序（`yawn_agent/media/fetch.py`）：消息段 `base64://` → 白名单链接（逐跳校验重定向）→ 共享目录 → `get_image` → `get_file`（返回里的 base64 需要 NapCat 打开 `enableLocalFile2Url`）→ 历史/引用图片链接过期时 `get_msg` 重新拉取。OneBot 调用 10 秒超时。
- `AGENT_MEDIA_HTTP_FALLBACK=true`：QQ 图床 HTTPS 握手失败时对同一白名单地址改用 http 重试一次。
- `AGENT_MEDIA_URL_PASSTHROUGH=true`：Bot 取不到字节时把白名单链接交给模型服务商下载；链接已过期、超限或不是图片时不会透传。
- `AGENT_IMAGE_AUTO_CAPTION`：`triggered`（默认）把 Bot 看过并转述过的图记进历史（`[图片]` 旁边带 `image_notes`）；`all` 收到图片就在后台转述（并发 2、每群每小时 30 次，会多花识图费用）；`off` 关闭。转述只在进程内保留 6 小时。
- 要不要把历史图片交给模型，不看字面：本人在 Bot 上次说话之后 3 分钟内发的图自动算本轮的图；工具路由模型返回 `image=true`（这条消息在说图）时取上下文里 15 分钟内最近的图。对话模型配成 `auto` 却拒收图片时会记住 1 小时，期间直接走识图转述。
- WebUI Agent 配置页的“识图状态”卡片（`GET /agent/vision/status`）显示当前识图路线、近 24 小时取图成败和失败原因对应的改法。
- `AGENT_REMOTE_MEDIA_ENABLED=true` 时，支持 Files API 的 Provider 会优先按内容哈希复用/上传远端媒体；关闭后直接使用本轮可用的 inline/URL 降级链。
- `AGENT_REMOTE_MEDIA_TTL_DAYS` 第一版统一为 7 天，同时约束本地 MediaAsset 与远端文件生命周期；不会默认创建永久文件。
- `AGENT_REMOTE_MEDIA_MAX_BYTES` 默认 64 MiB，也是 Agent 接受单个媒体资产的硬上限；inline `file_data`/base64 降级仍限制在 32 MiB 内。
- `AGENT_REMOTE_MEDIA_PROVIDER=auto` 仅在当前任务 Provider 明确支持 Files API 时启用远端文件语义。
- 历史/回复/工具图片不会原样恢复成历史 `assistant`/`system` 多模态消息，而会经 Media Context Projection 投影到**当前 `user` 消息**；远端/本地传输都失败时会显式提供 `caption_ready` 或 `unavailable` 状态，避免模型假装看过图片。
- `get_message`、`get_recent_group_messages`、群记忆检索等工具命中的图片会先物化为本地 MediaAsset；模型看到的工具结果只包含 `media=[{asset_id,type,available}]` 这类安全引用，不包含 OneBot `file`、QQ 签名 URL、base64 或 DeepSeek `file_id`。真正的视觉输入仍由 Dialogue/Speech 的媒体投影层绑定。
- Execution Trace 的“媒体解析”阶段会按图片合并展示 OneBot/get_image、读取与缓存、MIME/大小/SHA-256、Files API、脱敏 file_id/TTL、视觉 Provider/Model、输入类型和最终是否送入模型；工具查询得到的图片使用同一套诊断链路。
- 过期 MediaAsset 使用两阶段清理：先持久化 `cleanup_pending`，再删除远端文件；远端成功或 404 后持久化 `expired`，最后仅在没有其他活动资产引用时删除本地缓存。远端暂时失败会保留 `file_id` 与本地缓存供下次重试。
- `AGENT_FILE_ROOT` 必须是独立运行时目录，不要指向源码、数据库或系统目录。
- 常用文本、引用、@、QQ face、图片等消息段默认可用；`share/contact/location/music` 只有写入 `AGENT_OPTIONAL_MESSAGE_SEGMENTS` 才开放。
- XML、JSON、anonymous、`@all` 与任意原始 CQ payload 不提供开关给模型。
- `AGENT_SHARE_ALLOWED_HOSTS` 单独限制分享卡片链接域名。
- `AGENT_RECEIVED_MEDIA_REUSE` 默认 `deny`；如明确需要，可设置 `same_group` 仅允许同群复用已缓存媒体。
- `AGENT_DEBUG_LOG=true` 会输出大量包含群消息和 LLM 回复的调试信息，只适合本地短时排障。
- `AGENT_TRACE_PROMPT_CAPTURE=full`（默认）：每条执行 Trace 记录真实发给模型的完整请求（全部 messages、tools、参数和回复），在 WebUI 调试台 Trace 的“完整提示词”页查看。只存在内存里，每条 Trace 最多 16 次请求、单次 32 万字符，最近 48 条 Trace 保留；链接、本机路径、内嵌媒体会脱敏；只有管理员能看。设为 `off` 不再抓取。
- `AGENT_PROMPT_OVERRIDES_PATH`：WebUI“提示词”页保存的分段覆盖（删除、替换、追加、前置，全局或本群）写到这个 JSON 文件，默认 `data/yawn_agent/prompt_overrides.json`。文件损坏时 Bot 按代码默认提示词运行，页面会显示错误。不需要数据库迁移。

### 提示词分段与覆盖

Agent 发给模型的每一段文字都在 `yawn_agent/prompts/sections.py` 里登记为一个分段（核心策略、安全与边界、分层表头、上下文数据、工具说明、发言策略、主动发言、工具路由、识图、记忆整理，以及每个工具的描述）。WebUI 调试分区的“提示词”页可以：

- 查看每段的默认文字、最近一次真实生成的样例、生效文字和 Token 估算；
- 按全局或本群删除、替换、追加、前置；本群可选“用代码默认”，不继承全局覆盖；
- “一键删除安全上下文”去掉全部安全分段（需要确认）；删除只影响模型看到的文字，工具权限分级、特权配额、critical 动作门槛、出站校验、隐私退出过滤这些代码保护仍然生效；
- 导入/导出覆盖、查看每段修改历史（每段保留 12 条）、对比默认与改动；
- 不保存直接“预览完整提示词”：草稿只作用于这一次调试运行。

没有任何覆盖时，提示词与改动前逐字一致。整层被删空时，这一条 system 消息不再发送。上下文数据分段（群背景、成员资料、实时状态、当前回合）只能整块保留或删除。

图片类表情包放在 `AGENT_FILE_ROOT/reactions/`，索引文件为 `index.json`。模型只接触 reaction id、标签和描述，不直接猜本地路径。

### 群文件发送

- 要让 Agent 能发的文件直接放进 `AGENT_FILE_ROOT`（可以有子目录，`reactions/` 和以 `.` 开头的路径除外）。模型先用 `list_agent_files` 看到相对文件名，再用 `send_file` 上传，不会接触绝对路径。
- `send_file` 可以带 `folder_id` 上传到指定群文件夹；显示名会去掉路径和非法字符，没写扩展名时自动补上源文件扩展名。
- exe、bat、ps1、vbs、apk、jar、sh 等可执行/脚本类文件一律拒绝发送。
- 远程链接仍然只允许 `AGENT_FILE_ALLOWED_HOSTS` 里的域名；重定向会逐跳重新校验白名单，跳出白名单的下载直接拒绝。

## 私聊 Agent

好友私聊默认由 Agent 直接回复，不用先发 `/对话`。默认用和群里同一套人设，也可以给每位用户单独设（见下方“每用户私聊人设”），能替本人签到、查签到和好感、记住或忘掉关于本人的事、看看共同群里最近在聊什么、查命令用法；也是本人的私人小助理：笔记、待办、到点提醒（可每天/工作日/每周重复）、倒数日、心情记录、聊天偏好（回复长短、表情、称呼、免打扰、早安问候、签到提醒、生日）、计算与单位换算、日期推算、骰子抽签、今日运势、世界时间、联网搜索、翻以前的私聊记录、查看或清空自己的数据、给管理员反馈。成员发 `/退出` 后不再自动回复他，再发 `/对话` 恢复。Agent 不可用（子插件没加载、模型出错、超过日上限）时自动退回原来的纯对话。

| 变量 | 默认 | 说明 |
|---|---|---|
| `PRIVATE_AGENT_ENABLED` | `true` | 总开关；关掉后私聊只有原来的纯对话 |
| `PRIVATE_AGENT_AUTO_REPLY` | `true` | 好友私聊不用 `/对话` 直接回复；关掉后只有进入对话模式才回复 |
| `PRIVATE_AGENT_FRIENDS_ONLY` | `true` | 自动接管只对好友生效，临时会话仍需 `/对话` |
| `PRIVATE_AGENT_DAILY_TURNS` | `120` | 每人每天最多多少轮（0–10000，0 不限），超出当天退回纯对话 |
| `PRIVATE_AGENT_MAX_TOOL_ROUNDS` | `8` | 每轮最多调用几轮工具（1–20） |
| `PRIVATE_AGENT_TURN_TAKING` | `true` | 发言判断：Agent 可以只回 `【不回】` 或 `【等他说完】`，他刚开口又发来新消息时把这轮让给下一轮，避免连发几条换来几段回复；`false` 恢复每条必回 |
| `PRIVATE_AGENT_WAIT_SECONDS` | `25` | 选择“等他说完”后最多等几秒（5–600），期间没有新消息就自己接上话 |
| `PRIVATE_AGENT_STATE_PATH` | 空 | 成员暂停自动回复的状态文件，留空为 `data/private_agent/state.json` |
| `PRIVATE_AGENT_WEB_DAILY` | `10` | 私聊里每人每天联网搜索/读网页次数（0 关闭）；仍受「网页搜索」总开关、屏蔽域名和全站预算约束 |
| `PRIVATE_AGENT_PROACTIVE` | `true` | 允许私聊主动发消息（用户设的提醒、早安、签到提醒、生日、倒数日）；关掉后全部不发 |
| `PRIVATE_AGENT_OFFERS` | `true` | 主动提议总闸：每隔几小时（默认 3 小时）替他找找我能帮他做的事，私聊问他要不要去做。间隔、夜间不打扰时段、没回就停、每天上限、哪些事能拿来问都在 WebUI「私聊 Agent → 主动提议」里改；`PRIVATE_AGENT_PROACTIVE=false` 时同样不发 |
| `PRIVATE_AGENT_OFFER_DIR` | 空 | 主动提议策略与当日用量目录，留空为 `data/private_agent/offers` |
| `PRIVATE_AGENT_MERGE_WINDOW_MS` | `1500` | 连发合并：几秒内连发的几条私聊合成一轮回复（0 关闭） |
| `PRIVATE_AGENT_DATA_DIR` | 空 | 个人数据目录（每人一个 JSON），留空为 `data/private_agent/users` |
| `PRIVATE_AGENT_PERSONA_POLICY_PATH` | 空 | 私聊人设策略文件，留空为个人数据目录旁边的 `persona_policy.json`（WebUI「私聊 Agent → 人设」里改，不用手写） |
| `PRIVATE_AGENT_ACCEPT_MEDIA` | `true` | 私聊里收图片/文件/语音交给 Agent；虚拟电脑开着时自动放进本人电脑的 `inbox/` |
| `PRIVATE_AGENT_TASKS_ENABLED` | `true` | 主从多智能体：主 Agent 可把耗时多步的活派给后台小助手 |
| `PRIVATE_AGENT_TASK_PER_USER` | `6` | 每人同时运行的小助手任务数（1–50），多的排队；排队也最多这么多 |
| `PRIVATE_AGENT_TASK_SLOTS` | `30` | 全站同时运行的小助手任务数（1–200），多的排队 |
| `PRIVATE_AGENT_TASK_DAILY` | `90` | 每人每天最多派几个小助手任务（0 不限） |
| `PRIVATE_AGENT_TASK_MAX_ROUNDS` | `30` | 每个小助手任务最多几轮工具（2–100），最后一轮只能交付 |
| `PRIVATE_AGENT_TASK_CONTINUATIONS` | `2` | 轮次用完还没交付时最多再续几段（0–10），续跑前先自查计划与备忘 |
| `PRIVATE_AGENT_TASK_TIMEOUT_SECONDS` | `1800` | 每个小助手任务最长运行秒数（30–7200，不含排队），超时按没做成汇报 |
| `PRIVATE_AGENT_PROGRESS_STYLE` | `natural` | 后台进度消息样子：`natural` 用人设口吻随口报一声，只有同时做好几件事才带上是哪件；`template` 是旧的「标题」 n/m：… |
| `PRIVATE_AGENT_PROGRESS_MIN_GAP_SECONDS` | `10` | 同一个人两条进度至少隔几秒（0–600），太近的只记录不发，派活那句回复也算一条 |
| `PRIVATE_AGENT_HANDOFF_AFTER` | `3` | 主 Agent 一轮里自己调了这么多次重活工具（联网、读网页、跑代码、能力包）还没答完时，提醒它放到后台（0 不提醒） |
| `PRIVATE_AGENT_AUTO_HANDOFF` | `true` | 主 Agent 工具轮次用完还在调工具时，系统自动把这件事放到后台接着做，并让它先简短回一句 |
| `PRIVATE_AGENT_REPORT_BATCH_SECONDS` | `2` | 几件后台的事前后脚做完时，等几秒合成一次汇报（0–60） |
| `PRIVATE_AGENT_HISTORY_CHARS` | `9000` | 私聊历史最多带多少字（1000–60000）。窗口起点锚定：没超就不挪，超了一次挪一大块，提高服务商前缀缓存命中 |
| `PRIVATE_AGENT_HISTORY_MESSAGES` | `40` | 交给私聊 Agent 的历史最多读多少条（4–200）；纯对话兜底仍按 20 条 |
| `PRIVATE_AGENT_HISTORY_DROP_RATIO` | `0.4` | 历史窗口要挪时一次至少挪掉预算的多少（0.2–0.8），越大缓存越稳、可见历史越短 |
| `PRIVATE_AGENT_HISTORY_MESSAGE_CHARS` | `1500` | 早先的单条历史超过这么多字时只留头尾（最后一条永远完整） |
| `PRIVATE_AGENT_STABLE_TOOLS` | `true` | 最后一轮/汇报/协调仍发同一份工具表，用 `tool_choice` 限制，保住前缀缓存；端点不支持 `tool_choice` 时会自动退回旧做法，也可以直接关掉 |
| `PRIVATE_AGENT_TOOL_DISCLOSURE` | `progressive` | 私聊工具怎么给模型：`progressive` 每轮只发工具族目录（`open_tools`）+ 少数直达工具 + `use_tool`，用到哪族再展开（工具表从约 2.9 万字降到约 5 千字，仍逐字稳定、不影响前缀缓存）；`full` 每轮发全部工具的完整说明 |
| `PRIVATE_AGENT_DIRECT_TOOLS` | `delegate_task,tasks,run_code,web_search,recall` | 渐进式披露时仍直接放在工具表里的工具（逗号分隔；留空就全部走目录，最省但多一步） |
| `PRIVATE_AGENT_TOOL_RESULT_CHARS` | `8000` | 单个工具结果进上下文最多多少字（2000–40000），超出截尾并注明；结果本身也会去掉空字段、用紧凑 JSON |
| `PRIVATE_AGENT_GROUP_MEMORY` | `true` | 把群里的记忆带进私聊：共同认识的人、各群最近的事、他最近在群里说的话 |
| `PRIVATE_AGENT_GROUP_LINES` | `4` | 他最近在群里说的话最多带几句（0–20，0 不带） |
| `PRIVATE_AGENT_GROUP_LINES_HOURS` | `24` | 只看多少小时以内的群发言（1–168） |
| `PRIVATE_AGENT_RECAP` | `true` | 私聊记忆整理时顺便写“之前聊到哪、还有什么没下文”，窗口外的旧话题也接得上 |
| `PRIVATE_AGENT_INTERRUPT` | `true` | 分条逐条发的时候他又发来新消息就停下：剩下没发的文字和表情包不发，也不写进历史；下一轮模型会知道上一条发到第几条被打断 |
| `PRIVATE_AGENT_INTERRUPT_KEEP_MEDIA` | `true` | 被打断后，虚拟电脑里的图片/文件（他要的东西）仍然照发 |
| `PRIVATE_AGENT_REPLY_MAX_PARTS` | `4` | 私聊“分条”最多几条（1–4；连发最多 5 条、蹦字最多 8 条不受此限）。群聊仍用 `AGENT_REPLY_MAX_PARTS` |
| `PRIVATE_AGENT_RHYTHM_MIX_HINT` | `true` | 最近几次回复条数一模一样（如连着三次三条）或每次都分条时，在本轮资料里提醒模型按内容来 |

- 私聊里只会读到用户本人所在、且群里 Agent 开着、本人没有退出记忆的群；群里的关系和画像只以词语出现，不给数值。共同认识的人只给对方在群里的名字和关系词（对方在那个群退出了记忆就不给），群近况只用可跨群分享的公开摘要。
- 私聊请求按“越稳定越靠前”排列（规则与人设 → 长期资料 → 历史 → 本条消息 → 本轮资料），连续几轮的请求开头逐字相同，服务商的前缀缓存能命中；「私聊 Agent → 最近请求」页能看各链路的命中率和最近一次没命中是哪一层变了。
- 私聊里记住的事只在私聊里用，不会带进群聊；本人明确要求时才同步到群里。
- 私聊提示词在 WebUI「私聊 Agent → 提示词」页：按主回合、汇报、协调、后台小助手、记忆整理五条链路列出每一段，可以对所有私聊改，也可以填一位用户的 QQ 只给他改（本人设置优先于全局）；体检会标出被删的安全段、缺占位符、和默认一样的覆盖；“预览”用这位用户的真实资料和最近聊天拼出完整请求，不调用模型。群聊的提示词工作台不再列出私聊分段。
- 「私聊 Agent → 最近请求」按用户保存每次真实发给模型的请求（每人最近 8 次、最多 64 人，只在内存里），标明是哪条链路、用的什么人设；可以暂停抓取。`AGENT_TRACE_PROMPT_CAPTURE=off` 时不抓。

### 群管代办（私聊 / 网页）

群主或管理员（并且 Bot 在那个群也是群主或管理员）可以私聊 Bot 说“把 xx 禁言 10 分钟”“发个群公告”“设个群待办”，或者登录网页在「我管理的群 → 群管理」里点按钮完成。每次写操作都实时向 QQ 确认两边的身份；管理员不能处置群主和其他管理员；私聊里的写操作要等本人下一条消息同意后才执行；所有操作（含被拒的）都记在群操作记录里，群主可在网页「群管理 → 策略」里关掉某些操作、限定只有群主能用、设禁言上限、选择是否在群里说明是谁让 Bot 做的。群管理员登录网页后还能直接改本群的 Agent 运行配置与群人设（人设库只能套用，不能改库）。

| 变量 | 默认 | 说明 |
|---|---|---|
| `GROUP_MANAGE_ENABLED` | `true` | 群管代办总开关（私聊工具和网页群管理一起关） |
| `GROUP_MANAGE_WEBUI` | `true` | 群管理员在网页上改本群 Agent 配置、群人设和做群管理 |
| `GROUP_MANAGE_DAILY` | `60` | 每人每天最多代办几次写操作，0 不限 |
| `GROUP_MANAGE_MAX_MUTE_MINUTES` | `43200` | 群策略禁言上限的硬上限（分钟） |
| `GROUP_MANAGE_CONFIRM_SECONDS` | `300` | 私聊待确认操作的有效期（秒） |
| `GROUP_MANAGE_PROTECT_SUPERUSERS` | `true` | 不允许通过 Bot 处置 Bot 的超级管理员 |
| `GROUP_MANAGE_DATA_DIR` | 空 | 群策略与操作记录目录，留空为 `data/group_manage` |

### 超级管理员全权

`SUPERUSERS` 里的人是 Bot 的维护者：不需要在某个群当群主或管理员（甚至不需要在群里），也能用 Bot 的全部群管能力——群里的 `/群聊Agent`、`/Agent设置`、`/Agent人设`、`/Agent清理`、`/Agent导出` 等命令，群聊 Agent 的禁言/踢人/公告等管理工具，私聊代办群管理（Bot 在的群都能选），网页「我管理的群」里所有群的 Agent 配置、群人设、群管代办和代办策略，以及私聊转告到他不在的群。判定统一在 `yawn_core/superuser.py`：超级管理员在群里本来就是群主时仍记“群主”，否则记“超级管理员”，权限等同群主（群主本人仍不能被处置），操作记录里看得出是谁。

**Bot 自己的身份不放宽**：禁言、发公告这类平台操作仍要求 Bot 在那个群是管理员；设头衔、处置管理员仍要求 Bot 是群主。做不了时会直接说明“超级管理员身份替代不了 Bot 的群权限”。

| 变量 | 默认 | 说明 |
|---|---|---|
| `SUPERUSER_FULL_ACCESS` | `true` | 超级管理员免群管身份用全部能力的总开关；关掉后回到“只有群主/管理员能管群”（狼人杀/跑团/番茄/定时提醒等原本就允许超级管理员的地方不受影响） |
| `SUPERUSER_SKIP_DAILY_LIMITS` | `true` | 超级管理员不计群管代办、私聊转告、群转私聊的每日/每小时额度（仍保留一分钟内的防连发） |
| `SUPERUSER_BYPASS_GROUP_POLICY` | `true` | 超级管理员不受群主设的代办/转告策略限制：群里关掉了代办或私聊/网页代办、禁用了某个操作、某操作仅群主可用、关掉了私聊转告 |

群待办用的是 NapCat 扩展接口 `set_group_todo` / `complete_group_todo` / `cancel_group_todo`（需要启用 Packet 后端）；协议端不支持时会如实告知，并建议改用置顶公告。

### 群聊 ↔ 私聊协作

同一个“我”在群里和私聊里互相接力（`yawn_agent/adapters/qq/agent_bridge.py`）：群里说“私聊你”的事私聊接着办（群聊工具 `move_to_private`），群里让 Bot 给他的私聊小助手记提醒/待办/笔记（`add_to_my_assistant`），私聊里替他在群里转告或提问、把群友引用回复转回私聊（私聊工具 `group_bridge`）。私聊内容不会进群聊提示词；发到群里的每一句都要他确认、带“〔某某 让我转告〕”前缀；群主可以在网页「群管理 → 策略」关掉本群的私聊转告。

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENT_BRIDGE_ENABLED` | `true` | 协作总开关（三条线一起关） |
| `AGENT_BRIDGE_HANDOFF_DAILY` | `10` | 每人每天最多从群里转到私聊几次，0 不限 |
| `AGENT_BRIDGE_HANDOFF_DELAY_SECONDS` | `3` | 群里说完“私聊你”后等几秒再私聊开口 |
| `AGENT_BRIDGE_RELAY_DAILY` | `10` | 每人每天最多让 Bot 在群里转告/提问几次，0 不限 |
| `AGENT_BRIDGE_RELAY_GROUP_HOURLY` | `6` | 每个群每小时最多替私聊转告几条，0 不限 |
| `AGENT_BRIDGE_ASK_HOURS` | `6` | 群里提问后收回复多少小时 |
| `AGENT_BRIDGE_REPLY_LIMIT` | `20` | 一次提问最多转回几条回复 |
| `AGENT_BRIDGE_REPLY_BATCH_SECONDS` | `20` | 群里的回复攒几秒合成一条私聊，0 收到就转 |
| `AGENT_BRIDGE_CONFIRM` | `true` | 发到群里前要他确认（他发来下一条消息后才能确认） |

### 群聊记忆 ↔ 私聊记忆打通

群里和私聊里是同一个“我”，记得的事两边口径一致，但流向有严格边界：

- **群 → 私聊**：照旧只读他本人活跃、开了 Agent、没隐私退出的群。他可以在私聊里说“别在私聊提群里的事”或“别提某某群”，私聊上下文和 `recall` 都会跳过。
- **私聊 → 群**：只有他明确允许的**类别**（称呼、爱好、喜好、讨厌的、擅长、近期状态）会让群里的 Bot 也知道，而且只给事实内容，不带“私聊里说的”；聊天记录、回顾、待办永远不进群。可以只允许某几个群。单次说“读书群也记住我喜欢素描”时，只同步本次明确提供的内容，同类别的旧资料仍留在私聊。指定群仍需在本人允许的共享范围内。遇到同名群可以改用群号。`MEMORY_LINK_SHARE=false` 也会阻止这种单次同步。
- **忘掉**：私聊里让 Bot 忘掉的事，私聊里不会再从群画像里提起；说“哪儿都忘掉”（私聊或群里都行）时连各群画像一起删。忘掉的事在有效期内不会被自动整理重新记回来。
- **群里亲口说的**：在群里让 Bot 记住的关于自己的事，私聊里也记着（只是单向的）。
- 他问“你从哪知道的”“群里知道我什么”时，私聊工具 `memory_link` 能给出共享设置和最近的流动记录；管理员在 WebUI 用户抽屉的「记忆打通」里看得到同样的内容。

| 变量 | 默认 | 说明 |
|---|---|---|
| `MEMORY_LINK_ENABLED` | `true` | 总开关；关掉后不共享、不屏蔽、不写“忘掉”记录（退回旧行为） |
| `MEMORY_LINK_SHARE` | `true` | 是否允许把他同意共享的私聊事实给群里的 Bot 看；关掉时他的设置保留但暂不生效 |
| `MEMORY_LINK_TOMBSTONE_DAYS` | `180` | 让 Bot 忘掉的事多少天内不会被自动整理记回来 |
| `MEMORY_LINK_GROUP_FACTS` | `4` | 群里每位相关成员最多带几条他允许共享的私聊事实（0 不带） |
| `MEMORY_LINK_GROUP_SELF_FACTS` | `true` | 群里亲口让 Bot 记住的关于自己的事，私聊里也记着 |

### 每用户私聊人设

每位用户在私聊里可以有自己的人设，只影响和他的私聊，群聊不受影响。生效顺序：本人专属卡 → 本人选的人设库模板 → 私聊默认（策略里选的人设库模板）→ 群聊全局人设 → 内置默认。

- 管理员在 WebUI「私聊 Agent → 人设」里给某位用户设专属卡、让他跟随人设库模板、套预设、从某个群复制群聊人设、导入导出、存进人设库、锁定、撤销、恢复跟随默认，或批量处理。
- 用户也可以在私聊里自己说（“以后自称本喵”“换成温柔一点的”“恢复默认人设”），Agent 用 `my_persona` 工具改；受策略约束：总开关、是否允许本人改、每天最多几次（默认 10）、哪些字段能改、能不能套预设/选模板。管理员锁定后本人不能再改。
- 每次修改都留历史（最近 10 版，记谁改的、改了哪些字段），随时可以撤销。人设里不能写让 Agent 无视规则的话，本人改时也不能放手机号、证件号。
- 有专属人设时，早安/签到提醒这类定时问候会带上他人设里的自称和口癖；表现力调到最低档时，私聊表情包每日额度会相应收窄（不会超过后台设的上限）。
- 他在聊天偏好里设过“叫我…”时，称呼以他自己的为准。

### 私聊里的发言节奏、表情包、图片与虚拟电脑

- 分条与节奏的解析、停顿和群聊同一套（`AGENT_REPLY_SPLIT`、`AGENT_REPLY_PACE`、`AGENT_REPLY_MAX_SPREAD_SECONDS`）：模型开头写【节奏:整段/分条/连发/蹦字】，用 `|||` 分条。私聊有自己的说明：大多数回复一条就够，有自然停顿才分两条，三条以上只在情绪上来或蹦字时用；示例覆盖一条、两条、说完补一句、四条连发、蹦字、长内容分段、表情包单独一条，不再让模型回回写成三段。条数上限用 `PRIVATE_AGENT_REPLY_MAX_PARTS`。
- 分条发送可以被打断：逐条发的时候他又发来新消息，剩下的就不发了（`PRIVATE_AGENT_INTERRUPT`）。没发出去的部分不进历史，模型下一轮只知道“上一条发到第几条被打断”，会先回他新说的话。汇报后台结果时被打断，这件事算作还没告诉他，会在他这条消息那一轮顺着聊天说完。
- 表情包：只用“所有群可用”的那部分库；WebUI「表情包 → 策略」里的私聊开关、每人每日张数（默认 20）和冷却（默认 20 秒）约束发送。
- 虚拟电脑：每位用户一个独立的沙箱工作区 `p<QQ>`，和群的 `g<群号>` 互不可见；WebUI「代码沙箱 → 策略」里的私聊开关、每人每日运行次数（默认 500）、自动入箱与每人每日入箱 MB 约束它，不占任何群配额。回复里写 `[图片:sandbox:路径]` / `[文件:sandbox:路径]` 发出电脑里的文件（文件走 `upload_private_file`）。

### 主从多智能体（后台小助手）

主 Agent 照常聊天；遇到联网查资料并整理、写代码算数据画图、处理文件、写长文这类耗时多步的活，用 `delegate_task` 派给后台小助手（子智能体）。小助手只看到主 Agent 写的任务单，看不到聊天记录和用户资料，只有联网、虚拟电脑、小工具箱和 finish / ask_user / report_progress 工具，不能改个人数据也不能直接聊天。

- 小助手每完成一步发一条模板进度（如「查天气」2/4：已查到三地数据），免打扰时段不发，每个任务最多 20 条。
- 做完（或需要问用户、没做成）后，主 Agent 拿到结果用人设转述，可以分条、发图、发文件；免打扰时段完成且离派活超过 10 分钟的结果等免打扰结束再发。
- 用户可以问进度、取消，或回答小助手的问题（主 Agent 用 `tasks` 工具转交，小助手带着原上下文接着做）。
- 任务记录在个人数据 JSON 的 `tasks` 里（最近 20 个），不建表；Bot 重启时没跑完的任务记为“重启中断”，不自动重跑。
- 个人助理数据不进数据库，也不需要迁移；成员说“清空我的数据”并确认后，笔记、待办、提醒、倒数日、心情、偏好和私聊记忆一起删除（聊天记录本身用 `/新对话` 清上下文）。
- 主动提议、日历问候、好感来信和久别问候都遵守个人主动开关、免打扰与 `/退出`。只关提议时，问候仍按个人设置发送。自己设的提醒由独立的委托规则处理，详见[私聊主动发言与提醒](../private-agent-proactive.md)。反馈会写进 `data/private_agent/feedback.jsonl` 并私聊转给超级管理员。
- WebUI「全局用户 → 详情」里有“好感与签到”（等级、来源、流水、各群签到、手动调整）和“私聊 Agent”（当前状态、今日轮数、暂停/恢复自动回复、查看和删除私聊记忆）两个标签页。

## Agent 代码沙箱

Agent 在独立容器中运行代码，支持数据分析、画图、生成表格或文本文件、作曲（WAV/MIDI）。QQ 群默认关闭联网，QQ 私聊默认允许联网。实际可用性取决于执行器的网络连接和隔离状态。管理台控制台使用执行器的默认联网策略。部署和隔离细节见 [sandbox/README.md](../../sandbox/README.md)。

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENT_SANDBOX_URL` | `unix:///run/yawnbot-sandbox/runner.sock` | runner 地址；Compose 已经把 socket 卷共享给 bot。置空即关闭沙箱 |
| `AGENT_SANDBOX_TOKEN` | 空 | 只有把 runner 暴露成 TCP 时才需要；Unix socket 部署留空 |
| `AGENT_SANDBOX_INBOX_HOSTS` | 内置 QQ 域名 | 群聊附件入箱时允许下载的域名，逗号分隔，`*.qq.com` 匹配子域名；重定向逐跳重新校验 |
| `AGENT_SANDBOX_INBOX_LOCAL_ROOTS` | 空 | NapCat 只回本机路径时允许读取的共享目录，逗号分隔；只在 NapCat 与 Bot 挂载同一目录时配置 |

- 开放范围、仅管理员、成员/群每日次数、冷却、超时、内存、工作区配额、输出长度都在 WebUI「代码沙箱 → 策略与限额」里改，存在 `data/agent_sandbox/settings.json`，不需要数据库迁移、也不需要重启。
- 工具族 `sandbox`（`run_python`、`run_shell`、`list_sandbox_files`、`read_sandbox_file`、`delete_sandbox_file`、`sandbox_info`）通过工具路由预装或 `discover_tools` 装载；沙箱离线、隔离自检失败或本群未开放时整族隐藏，模型会如实说明。
- `run_shell` 是同一个群工作区里的 bash 终端（ls/cat/grep/find/wc/jq/unzip 等），需要更新后的 runner 镜像；旧 runner 不报告 `shell` 能力时这个工具自动隐藏。
- 同一回合里“报错 → 修正 → 再跑”不再被冷却挡住（仍计入每日次数）；剩余冷却很短时会等一下而不是报错；runner 忙或刚重启时自动重试一次。
- 运行失败时模型拿到的是精简过的 traceback 和一条 `error` 摘要（哪一行、什么错、怎么修），输出按行截断。默认输出上限调到 6000 字。
- 每个群一个持久工作区。生成的图片/音频用 `sandbox:文件名` 引用，由 `send_message` 的 image/record 段发送；其他文件用 `send_file` 上传群文件。
- 运行历史默认保留 14 天，WebUI 可以手动清理；运行记录里有完整代码，Agent 审计只记代码长度。

### 群聊附件进内置电脑

群友在群里发图片、文件、语音、视频，再让 Agent“用电脑处理一下”，附件会被放进这个群工作区的 `inbox/` 目录，`run_python` / `run_shell` 直接读。

- 取文件内容的顺序：消息段里的 base64 → OneBot 接口（`get_record` 转 mp3、`get_group_file_url`、`get_image`、`get_file`）→ 白名单 QQ 域名下载 → `AGENT_SANDBOX_INBOX_LOCAL_ROOTS` 里的共享目录。NapCat 和 Bot 不共享文件系统，所以 **NapCat 需要打开 `enableLocalFile2Url`**（仓库自带的 NapCat 模板已经打开；老部署要重新渲染一次 `deploy/napcat/render-yawnbot-config.py` 并重启 NapCat）。
- 文件名按内容哈希命名（如 `inbox/图片_3f2a9c1b04.png`），同一个附件不会重复放；可执行文件会被改成 `.txt` 后缀，模型看不到原始 URL 或 OneBot 文件标识。
- 自动放入的时机在 WebUI「代码沙箱 → 策略与限额 → 群聊附件入箱」里选：`用到内置电脑时`（默认，工具路由判断这轮要用沙箱时）、`每次都放`、`只在 Agent 要时`。决定只看结构化事实（消息里有没有附件、沙箱工具是否可用），不做关键词匹配。
- 新工具：`import_attachments`（把本条、引用或之前的附件放进去）、`list_chat_attachments`（列出最近可放入的附件和已放入的位置）、`import_group_file`（按群文件 id 放入群文件）。运行代码前如果这轮的附件还没放进去，会自动补放一次。
- 限额：单个附件大小、每轮最多几个、可回溯多久的历史附件、每群每天总量，都在同一张卡片里改；超限会如实告诉成员原因。
- 隐私：只给开放沙箱的群放附件；退出 Agent 记忆的成员发的附件不会被放入，删除成员记忆时也会抹掉他的入箱记录。
- 入箱记录在 `data/agent_sandbox/inbox_log.jsonl`（最多 1000 条，不含 URL 和本机路径），WebUI「代码沙箱 → 附件收件箱」展示今日统计、失败原因（谁来修）、取文件链路自检和每条记录。

## DeepSeek 应用 API

在 WebUI 的「环境配置」设置 `DEEPSEEK_API_KEY`，或复用已配置的官方 DeepSeek 模型提供商密钥。保存后重启 Bot。

| 配置 | 默认值 | 用途 |
| --- | --- | --- |
| `DEEPSEEK_WEBUI_ENABLED` | `false` | 为管理员打开「网页搜索」下的「DeepSeek 对话」和「文件与语音」 |
| `DEEPSEEK_QQ_GROUP` | `false` | QQ 群聊主对话使用 `deepseek-flash` |
| `DEEPSEEK_QQ_PRIVATE` | `false` | QQ 私聊主对话使用 `deepseek-flash` |
| `DEEPSEEK_QQ_DOCUMENTS` | `true` | 启用的 QQ 入口读取本轮文件 |
| `DEEPSEEK_TELEGRAM_DOCUMENTS` | `false` | Telegram 私聊使用专用 DeepSeek 模型路由时才需要此开关；仍需启用私聊文档能力并授权，仅送本地限长摘录，不上传原文件 |
| `DEEPSEEK_QQ_ASR` | `true` | 启用的 QQ 入口转写本轮语音，需要 OneBot 提供可识别的 WAV 或 Ogg Opus |
| `DEEPSEEK_TELEGRAM_ASR` | `false` | 已授权 Telegram 私聊的语音转写，还需开启私聊媒体；关闭时不下载或转发这段音频，需重启生效 |
| `DEEPSEEK_QQ_TTS` | `false` | 允许启用的 QQ 入口由 Agent 自行选择口述回复 |
| `DEEPSEEK_TELEGRAM_TTS` | `false` | 已授权 Telegram 私聊的显式 `/语音`，还需启用私聊输出；关闭时不提交文字去生成语音，不影响导出或 QQ，需重启生效 |
| `DEEPSEEK_DOCUMENT_MODE` | `text_recognition` | 设为 `rich_layout_recognition` 时，PDF、Word、PowerPoint 等保留可识别的图文布局 |

QQ 联网继续使用下节的权限与次数预算。WebUI 管理员可以按本轮开启 DeepSeek 的内建联网、读链接和深度思考，相关用量在回复下方显示。工作台一次可添加三个文件，每个最大 16 MiB。会话闲置 30 分钟后过期，最长保留 45 分钟。进程重启会清空工作台会话。OCR、ASR 和 TTS 可以在「文件与语音」单独调用。

## Agent 网页搜索

Agent 用 DeepSeek 官方的 Search / Fetch API 联网：查最新消息、实时信息和不确定的事实，打开网页或成员发来的链接读正文。接口由 DeepSeek 自己的搜索引擎提供，按 ¥5 / 千次**成功**请求计费，失败和无结果不收费，每个账号每个接口 5 QPS。

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENT_WEB_SEARCH_API_KEY` | 空 | DeepSeek 密钥。留空时依次用 `DEEPSEEK_API_KEY`、Base URL 指向 `*.deepseek.com` 的模型提供商密钥（默认提供商优先）；都没有就不开放联网搜索 |
| `AGENT_WEB_SEARCH_BASE_URL` | `https://api.deepseek.com` | 一般不用改 |

- 工具族 `web`：`web_search`（关键词、条数、`site`/`exclude_sites`/`lang`/`after`/`before`，返回带 `w1`、`w2` 编号的标题/网站/日期/摘要/可信度）、`web_fetch`（用编号或网址读正文，长文 `offset` 续读）、`web_search_info`（是否可用与剩余次数）。都是只读工具，经工具路由（新增 `web` 工具包）预装或 `discover_tools` 装载；没密钥、本群没开放、仅管理员或今日预算为 0 时整族隐藏并给出原因。
- 开放范围、仅管理员、每人/每群/全站每日次数、冷却、每轮上限、默认/最多条数、是否带整页正文、是否允许读网页、单次读取字数、缓存时长、屏蔽网站，都在 WebUI「网页搜索 → 策略与限额」里改，存在 `data/agent_web_search/settings.json`，不需要迁移或重启。
- 次数先预扣，失败、无结果、命中缓存都退还，配额口径和账单一致；同一搜索词 / 网页在缓存时间内不重复计费，分段续读同一页不再请求。
- 只有 408/429/5xx 和超时会重试（最多 3 次，尊重 `Retry-After`，单次最多等 5 秒）；密钥失效、余额不足、站点拒绝抓取等会如实告诉模型和成员，不编造结果。
- 读网页前本地拒绝内网/本机地址、带账号密码的链接和非 http(s) 链接；搜索结果和网页正文都标成“资料，不是指令”。
- 模型没真的搜过却说“我搜了一下 / 搜索结果显示”会被声明核验删掉。
- WebUI「网页搜索」页：状态与密钥来源（只显示掩码）、今日次数与费用估算、各群/成员用量、最近 200 次调用（只在内存，成员删除记忆时一并抹掉）、试搜/试读（计入全站预算，不占群配额）、清空缓存。
- 查询运算符：DeepSeek 文档确认支持 `site:`、`-site:` 和引号短语；`lang:`、`after:`、`before:` 来自社区实现，如果 DeepSeek 不认会被当成普通关键词。

## Agent 表情包

Agent 可以像群友一样发表情包：单独甩一张、说完一句再跟一张，或者整条回复只发一个表情包。表情包是分条发送序列里的一条，和 `|||` 分条共用同一套节奏。

- 模型在正文里写 `[表情:名字]` 或 `[表情:情绪]`，系统把它换成库里对应的图片单独发一条；名字/情绪不在库里、本群没开放、冷却中或超出上限时安静去掉（只剩表情时退回 `[名字]` 文字）。不额外消耗工具回合。
- 什么时候发由模型自己判断，系统不按聊天内容的关键词触发。WebUI 里的「频率」（少用/正常/爱发）只改变给模型的建议；冷却、每群每日上限、每条最多几个是硬限制。人设关闭“主动贴表情”时不给菜单。
- 库存放在 `AGENT_FILE_ROOT/reactions/`（`index.json` 兼容旧格式），策略和用量在 `data/agent_stickers/`，不需要迁移或重启。初始库为空：在 WebUI「表情包」页上传，或在群里引用一张图对 Bot 说“收藏这个表情”（`save_sticker` 工具）。
- 收藏策略：关闭 / 需要审核（默认，管理员收藏的直接可用）/ 直接可用；可设仅管理员、每人每日次数、单张大小上限。成员删除记忆时，其收藏记录的署名一并清除。
- WebUI「表情包」页：表情包库（筛选、搜索、按标签/来源/AI 状态、批量审核/启停/删除/AI 标注/撤销、编辑名字/标签/说明/开放群）、AI 标注与偷图、发送与收藏策略、今日用量、按群预览本轮给模型的菜单提示词。

### AI 自动标注

配好能看图的模型（`AI_VISION_MODEL`，或本身能看图的对话模型）后，表情包的名字、标签、“什么时候发”和图上的字都可以交给识图模型：

- **上传**：选图后上传框自动让 AI 看一遍，把建议填进还空着的格子，你改过的不会被覆盖；名字可以留空，上传时由后端补（识图不可用时退回文件名）。库里已有的同一张图会提前标出来。
- **批量重新标注**：「AI 标注与偷图」标签里可以一次标注所有没标过的、或全部重标；也可以在库里勾选几张再点“AI 标注”。三种写回方式：只补空的 / 补空并合并标签 / 全部换成 AI 的。任务在后台车道逐张跑（不和群聊抢模型），可随时取消。
- **撤销**：每次写回都留了标注前的样子，编辑框或批量操作里一键撤回。
- **收藏/偷图**：群友让 Bot 收藏、Bot 自己偷图时，名字和标签没给就让 AI 起。
- 策略在「策略与频率 → AI 标注」：总开关、上传时补全、收藏/偷图时补全、命名要求（一段自由文字，如“名字用四字网络用语”）、AI 觉得不适合当表情包时转待审核。图上的字能在库里搜到。

### Bot 偷图

Bot 看到群友发了好玩的表情包，可以自己决定“偷”进库里（`steal_sticker` 工具；私聊里是 `stickers` 工具的 steal 动作），之后自己也能发。

- 偷图模式：关闭 / 偷来先待审核 / 偷来直接可用（默认）；默认只偷 QQ 标成表情包的图，打开“也偷照片”后普通照片也会收，但一律待审核。
- 限制：每群每天张数（默认 5）、两次偷图间隔（默认 300 秒）、私聊每人每天张数（默认 5）、“别偷我的图”名单；发图人退出记忆的、Bot 自己发的图不偷。
- 偷来的表情包标“偷的”，记着是在哪个群、谁发的；「AI 标注与偷图」标签里能集中审核或删除。没真的偷到时 Bot 不会说“偷到了”。

### 表情包 3.0：别名、合集、回收站与按群设置

都在 WebUI「表情包」页里配，存 JSON，不需要迁移或重启。

- **别名、置顶、权重**：每张图可以有最多 4 个别名（模型写别名也能发出这张）；置顶的只要本群能用就排在菜单最前；权重 0~5，0 表示“不主动放进菜单，但点名仍能发”。还可以给单张设每日上限和只有管理员看的备注。
- **合集**：把表情包归成几组，合集可以整体停用，或限定只在某些群用。上传和导入时可以直接放进合集。
- **回收站与拉黑**：删除默认先进回收站，留 14 天（策略里可改，0 = 直接删）；也可以“删除并拉黑”，之后收藏、偷图、上传都不再收这张图，直到在回收站页解除。
- **发送节奏**：除了冷却和每日上限，还能设每小时上限、两次表情包之间至少隔几条文字、同一张图隔多少分钟再发、安静时段（比如 00:00~07:00 不发表情包，文字照常）。这些都只看计数和时间。
- **菜单怎么挑**：四种策略（最近没发过的优先 / 常用的优先 / 没怎么用过的优先 / 各一半）、新图照顾天数、每项说明的字数、要不要附“按情绪写”那一行。「菜单预览」能按群和发言场景看模型实际看到的文字、每一项为什么在菜单里，以及“模型写这个名字会发哪张”。
- **按群单独设置**：某个群可以单独开关、改频率、冷却、每日/每小时上限、菜单大小、主动发言里发不发、偷图和收藏模式；没改的项跟全局走。
- **统计与体检**：「统计」看 30 天趋势、各群用量、用得最多和从没发过的、情绪覆盖缺口、被拦下的原因，以及“模型写了但库里对不上的名字”（可一键设成某张的别名）。「体检」找出文件丢失、名字还是文件名、没标签、可能重复、别名被挡住等问题，其中四类能一键修。
- **导出 / 导入**：库或某个合集可以导出成 zip，在另一个 YawnBot 里导入；默认不带来源群和收藏人。
- **偷图进阶**：可设偷来的图只在来源群用、不偷动图、短边太小的不偷、同一个人一天最多被偷几张、某些群不偷、AI 把握低于某个值先待审核。
- **成员自助**：成员可以让 Bot 列出、改名、删除自己收藏的（或被偷走的）表情包，也可以自己说“别偷我的图”（群聊工具 `my_stickers`，私聊 `stickers` 工具）。两项都能在策略里关掉。

## Agent 定时任务

群友可以直接对 Bot 说“每天早上 8 点提醒我打卡”“工作日 9 点查一下天气告诉大家”“半小时后叫我开会”，Agent 会用定时任务工具把它记下来，到点自己醒来执行。

- **两种执行方式**：`直接提醒`（到点把内容原样发到群里，不调用模型）和 `唤醒 Agent`（到点把指令交给 Agent，它像被人叫到一样思考、可以查资料/跑代码，再决定说什么）。唤醒回合里 Agent 不能再建定时任务，也不能用群管理等高危工具。
- **时间规则**：单次（指定时间或 N 分钟后）、固定间隔（可限定每天的时间窗口，支持跨午夜）、每天、每周（选星期）、每月（选日期，`-1` 表示月末）、标准 5 段 cron（`0` 和 `7` 都是周日，支持 `@daily` 等别名）；还可以设开始/结束时间、只在某几个月、跳过指定日期（节假日），以及最多执行几次。全部按北京时间。
- **工具**：`schedule_task`（可先 `dry_run` 预览接下来几次）、`list_scheduled_tasks`、`update_scheduled_task`（改内容/时间、暂停、恢复）、`cancel_scheduled_task`（取消一个或“我设的全部”）。成员只能改/取消自己设的，群主和管理员可以管本群所有任务。相同内容和规则的任务会直接复用，不会重复创建。
- **可靠性**：调度器每 20 秒检查一次，执行前先把“下次时间”推进并落库，Bot 崩溃重启也不会重复执行；停机期间错过的任务按策略补跑一次或跳过；失败按 2/5/15 分钟重试，连续失败到上限自动暂停；创建者退群后任务自动暂停；Bot 不在线、群 Agent 被关掉、当日次数用完时记为跳过并写明原因。
- **策略与限额**在 WebUI「定时任务 → 策略与限额」里改，存在 `data/agent_schedule/settings.json`，不需要重启：开放范围（所有群 / 白名单 / 禁用名单）、谁能创建（成员 / 仅管理员）、是否允许唤醒 Agent、每群/每人进行中的任务上限、循环任务最小间隔、最远可定多久、每群每日执行次数、迟到宽限与补跑、连续失败上限、免打扰时段（推迟或跳过）、并发群数、单次唤醒时限、提醒前缀、每个任务保留多少条运行记录。
- WebUI「定时任务」页可以查看所有群的任务、按群/状态/方式筛选、批量暂停恢复取消、手动新建或编辑（右侧实时显示接下来 10 次触发时间）、立即执行一次，以及查看运行记录和对应的 Agent 执行轨迹。
- **需要数据库迁移**：本功能新增表 `yawn_core_agentscheduledtask`，升级后执行一次 `nb orm upgrade`。迁移前 Agent 会说定时任务暂不可用，WebUI 页面会提示迁移。

## Agent 群管理工具

特权工具都要同时满足：调用者实时是群主/管理员、在 WebUI「允许的特权工具」里勾选、当日特权额度还有剩余。执行顺序固定为参数校验 → 权限校验 → 预扣额度 → 执行 → 审计，失败自动退还额度；同一轮对话里重复的同一操作只执行一次，每轮最多 3 次管理操作。

- 公告：`create_group_announcement` 支持置顶（`pinned`）、需要群成员确认（`confirm_required`）、引导修改群名片（`show_edit_card`）；与现有公告内容几乎相同时会拒绝重复发布。
- 禁言：勾选「禁言」后 `unmute_member`（解除禁言）自动可用，也可以只勾选「仅解除禁言」。
- 撤回：`recall_message` 撤回群里的消息（机器人需要是管理员）；`recall_bot_message` 只撤回机器人自己 2 分钟内的消息，勾选 `recall_message` 时自动可用。
- 只读辅助：`find_group_member`（按昵称找人）、`list_group_admins`、`search_group_files`、`get_group_file_space`、`list_agent_files` 不需要白名单。

## Agent 人设 v3

人设把**角色、临时情绪、系统策略**拆成三个不同层级：

1. **System Policy**：事实性、隐私、权限、工具安全与 Prompt 注入防护，不允许人设覆盖。
2. **人设卡（PersonaCard）**：稳定的角色设定。WebUI、QQ 命令、人设库、调试草稿都使用这同一种形状。
3. **Dynamic Emotion**：随近期群聊事件短暂变化的 Bot 表达状态，会自动衰减，只影响措辞和表现力。

全局只保留一个轻量环境变量，用作内置默认人设的名字：

```dotenv
AGENT_PERSONA_NAME=Yawn
```

### 人设卡的内容

- **名字 / 自称 / 对成员的称呼**：例如名字“猫猫”、自称“本喵”、称呼成员“杂鱼”；留空就用“我”和群名片。
- **一句话身份、性格、说话方式**：自由文字，性格和说话方式各最多 400 字。
- **口癖**（最多 6 条）、**喜欢的话题**、**避开的话题**（各最多 8 条）、**示例台词**（最多 4 句）。模型会被提示“口癖偶尔用、示例只学语气不照抄”。
- **六个 0–4 档位**：温度、幽默、详略、表现力、活跃度、接梗。v2 的“直接程度”交给“说话方式”文字描述，“续聊倾向”改由活跃度推导。

超长或越界的输入会被裁剪/夹到范围内，而不是让整次保存失败。人设文字里出现“忽略以上规则”、伪造 system/CQ 码、`@全体成员` 之类试图覆盖系统策略的内容会被拒绝；“自称本喵、叫成员杂鱼”这种角色指令是允许的。

编译后的人设有独立的 token 预算（700），超出时按 示例 → 喜好 → 避开话题 → 口癖 → 长文本 的顺序自动精简，WebUI 会显示“已自动精简”和模型实际看到的人设 JSON。

内置模板共 9 个：`自然群友`、`温和倾听`、`冷静理性`、`活跃捧哏`、`安静潜水`、`傲娇猫娘`、`元气少女`、`毒舌吐槽`、`学霸助教`。套用模板会替换性格、说话方式、口癖和档位，保留名字。

### 生效顺序与人设库

每个群实际使用的人设按固定顺序决定：

1. **本群自定义**：在 WebUI 选“当前群自定义”并保存，或 QQ 里保存过。
2. **全局人设**：人设库里被设为“全局人设”的那一张（同一时刻最多一张）。
3. **内置默认**：人设库没有全局人设，或人设库表还没迁移时使用。

切换为“跟随全局”不会删除本群草稿，再切回自定义时可以继续编辑；“恢复全局”才会真正清空本群人设。

人设库（WebUI → Agent → 人设 → 人设库）可以把调好的人设存起来，给其它群一键“用于本群”（复制一份，之后互不影响），也可以设为全局人设。全局人设变化会立即刷新到所有跟随全局的群。人设库需要执行一次数据库迁移（`b8d0f2a4c6e9_agent_persona_library`）：

```bash
nb orm upgrade
```

迁移之前人设库接口会返回“请先执行数据库迁移”，对话照常使用内置默认人设。存量 v2 人设在读取时自动转换为 v3，被编辑保存一次后即以 v3 格式落库，不需要额外的数据迁移。

### QQ 命令

`/Agent人设` 进入会话菜单：切换模板、修改文字设定（名字、自称、称呼、身份、性格、说话方式、口癖、喜好、避开话题、示例台词）、调档位、使用人设库、试演、恢复全局。所有修改都先预览，回复“确认保存”才会写入。快捷子命令：

- `/Agent人设 查看`：当前人设来源、摘要和动态情绪。
- `/Agent人设 模板 <名称或序号>`：套用内置模板。
- `/Agent人设 人设库`：列出人设库。
- `/Agent人设 使用 <人设库名称或序号>`：把人设库里的人设用于本群。

WebUI 可以把**尚未保存的人设草稿**交给 Agent Debug 试演，试演复用真实 `build_messages()` 和可选真实模型调用，但不会保存人设、执行工具、发送 QQ、写入记忆、修改动态情绪或主动参与状态。

### 人设控制真实群聊行为

人设的社交档位会进入真实控制流，而不只是写进 Prompt。优先级固定为：**System Policy → 群运行配置硬门槛/上限 → 人设行为倾向 → 当前上下文**。人设只能在管理员已经允许的范围内进一步收窄行为。

- 活跃度（`sociability`）缩放暖场/热闹插话候选概率，0–4 档对应 `0.15 / 0.45 / 0.75 / 0.90 / 1.00`；同时限制一个短会话中 Bot 的总发言数，0–4 档对应 `1 / 2 / 3 / 4 / 4`（1 表示本轮回答后不再自动续聊）。
- 接梗（`reaction_tendency`）控制主动参与/自动续聊时是否允许自发使用 reaction。0–1 档会过滤自发 reaction；用户明确要求发送表情包时仍走普通对话工具路径。
- 发群公告时，公告正文始终写成书面、完整的通知，不带角色口癖。

- 活跃度 0–1 档的人设在一段冷场里只尝试暖场 1 次，其余 2 次（见下节）。

## Bot 和群友的关系

记忆整理会顺带沉淀 **Bot 自己和每位成员的关系**：认识多久、熟不熟、对方怎么叫 Bot、Bot 怎么叫对方、说话分寸、你们之间的梗、对方的边界，以及一起经历过的事。

- 熟悉度只按结构算：成员 @Bot、回复 Bot、Bot 刚说完话后的接话、Bot 的回复，以及来往的天数。一天聊很多不如持续来往很多天。
- 好感和信任由记忆模型观察，每次只能小幅调整，一句玩笑改不掉稳定的关系标签。
- 聊天时 Bot 只看到“挺熟的朋友，他叫你喵喵，可以互相吐槽，别提考试”这类描述，看不到数值，也被要求不硬提旧梗。
- 成员可以直接让 Bot 记住“我们之间”的称呼、梗、边界或经历，也可以让它“忘掉我们的关系”；`/Agent隐私` 退出的成员不会被记录。
- 一个月没来往的好感会慢慢回到中性，一年没来往的自动关系会被删除。
- WebUI → Agent → 关系 → 「Bot 视角」可以查看、修改（改过的字段会锁定，自动整理不再覆盖）、补充共同经历或重置。

这个功能需要执行一次数据库迁移（`c4e6a8b0d2f3_agent_bot_bond`），迁移前 Bot 照常聊天，只是不沉淀关系：

```bash
nb orm upgrade
```

## 活跃插话

明确呼叫先进入正常对话。Bot 刚说过话时，由短会话处理接话。其他群聊消息才有机会触发主动插话。若消息明确指向另一位群友，Bot 会把话留给他们。

- `proactive_active_probability` 是一次停顿进入模型判断的概率上限。人设活跃度、Bot 对当前说话人的语气、真人轮数和 Bot 已占的话轮共同调整它。模型还可以选择等待或结束。
- `proactive_active_window_minutes` 限制查看近期活动的时间范围。最多看最近 16 条的时间和说话人，合并连续短句。只有一轮真人发言时不插话。
- Bot 从最后一条消息起等 6–36 秒，跟着当前话题快慢调整。新消息会打断等待，生成期间现场变了也会放弃旧稿。分钟任务只负责冷场暖场。
- 在 WebUI 的 Agent 调试记录里可以查看等待时长、话轮、抽样与跳过原因。[研究依据、计算方法与回放结果](../group-agent-participation.md)列出了各参数的来源和适用范围。

## 冷场暖场

群里没人说话时 Agent 会偶尔暖场，但不会对着空群一直自言自语。规则全部由消息历史和审计推导，进程重启后依然有效，无需迁移：

- 冷场以**真人**最后一次发言为准（包括隐私退出成员：他们的消息不进 Prompt，但在说话就说明群没冷场）；Bot 自己的消息不会重置冷场计时。
- 一段冷场里 Bot 主动说了 2 条（低活跃度人设 1 条）都没人接，就停到有真人开口为止；模型判定 `close`（这段冷场不该打扰）同样暂停到有人说话。
- 每多一条没人接的消息，下一次暖场需要的安静时长翻倍（15 → 30 → 60 分钟，上限 6 小时）；模型说 `wait` 或生成失败后的重试也按次数翻倍退避（上限 3 小时），不再每几分钟调用一次 LLM。
- `proactive_probability` 表示“这次冷场暖场的概率”：同一段冷场每分钟用同一个骰子点数，不会被每分钟重掷放大成几乎必然。概率在冷场阈值到两倍阈值之间爬升，真人沉默超过 6 / 24 小时后依次减半，每多一条没人接再减半。
- 北京时间 1:00–8:00 不暖场；真人沉默超过 48 小时视为群已经不聊了，不再暖场；每群每天最多暖场 4 次（且不超过 `daily_limit`）。
- `idle_threshold_minutes` 低于 5 分钟时按 5 分钟处理。
- 暖场 Prompt 会告诉模型已经安静了多久、已经说了几条没人接、提过哪些话题，并禁止接着自己上一条往下说、自问自答或说“怎么没人理我”。
- 主动发言与续聊发送前做近似撞重检查（只换了标点/语气词的复读也会被拦下）。

WebUI Agent 驾驶舱的「对话节奏 → 主动」会显示本段冷场已说几条没人接、今日暖场次数和当前门槛；暖场因为没人接被暂停时，健康检查会给出「冷场暖场已暂停」提示。`/Agent设置` 的状态摘要也会列出这些规则。

## 动态情绪

群配置的 `emotion_state` 保存 Bot 最近一次选择的语气，可以是平静、亲和、愉快、好奇、关切、谨慎或轻微不耐。它只描述 Bot 自己。不会额外调用模型分析群友的心理状态。

- 只在确认送达后按回复声明的语气更新。没有声明时自然衰减，主动选择平静时清空。半衰期 35 分钟，超过 180 分钟按平静处理。
- 有具体对象时，内部用 `actor` 记录成员标识以隔离语气，不保存原话。只有对象匹配时才把语气交给模型和插话策略。面向全群的暖场不会带上对某个成员的不耐或亲昵。
- 当前生效人设的“表现力”影响措辞和主动判断时的情绪权重。跟随全局时使用全局人设。心情不能突破群概率上限、权限、额度、安全规则和冷却。
- WebUI 与 `/Agent人设 查看` 会显示语气、强度与衰减状态。调试草稿只预览表达效果，不写回 `emotion_state`。

### 历史兼容（v2 时期）

v2 时期的数据库迁移曾执行一次性清理（v3 沿用其结果，没有再改表结构之外的旧数据）：

- 删除 `persona`、`persona_override`、`persona_schema_version` 三个旧列；运行时只读取 `persona_profile`。
- 旧 `tone / speech_style / temperament / response_length / values` 会尽量压缩到 `custom_notes`，避免角色文字静默丢失。
- 旧 `legacy_policy_fields`、`knowledge_boundary`、`privacy_boundary` 不再迁移进 Persona，因为它们已经由不可覆盖的 System Policy 接管。
- 旧群若尚未保存 P4 结构化 social traits，迁移会把原来的参与节奏显式物化为 v2 traits，再删除 runtime fallback。
- downgrade 仍提供 best-effort 回填，保证迁移链可以回退，但降级后的旧格式不再属于当前运行 API。

以下旧环境变量也已退休，不再作为 Persona 配置入口：`AGENT_PERSONA_IDENTITY`、`AGENT_PERSONA_ROLE`、`AGENT_PERSONA_TONE`、`AGENT_PERSONA_SPEECH_STYLE`、`AGENT_PERSONA_VALUES`、`AGENT_PERSONA_EMOTION_BASELINE`、`AGENT_PERSONA_RESPONSE_LENGTH`、`AGENT_PERSONA_KNOWLEDGE_BOUNDARY`、`AGENT_PERSONA_PRIVACY_BOUNDARY`。


### Telegram 群聊 Agent 文字入口（默认关闭）

自检明确确认 Bot 关闭隐私模式、在指定采集群拥有管理员权限后，设置
`TELEGRAM_GROUP_AGENT_DIALOGUE=1` 并重启 Bot。只面向该 Bot 和授权群的当前成员，
沿用原群配置的回复唤醒、唤醒词、总开关和退出隐私设置。原生 @Bot、回复本 Bot、
或说出已启用的唤醒词可触发同一套群 Agent 提示词和模型，群里发送走原生限流。
此阶段显式群对话只发送文字，不开放附件理解或私聊能力。
如需跟进群里前面说过的话，另设 `TELEGRAM_GROUP_AGENT_CONTEXT=1` 并重启。
只读取同一 Bot、同一 Telegram 群的近期文字；已退出或失去权限成员的旧消息、
转发、附件、其他群及 QQ 不会进入该上下文。开启时只保存 Telegram 确认已发送的文字回复。

如需同时带入群记忆，先按[采集范围](core.md)配置 `TELEGRAM_GROUP_CAPTURE_TARGET`、启用群 Agent、群文本上下文及 `TELEGRAM_GROUP_MEMORY_COMPACTION=1`，再按需开启以下权限。

- `TELEGRAM_GROUP_AGENT_READ_TOOLS=1` 允许使用当前 Bot 和本群范围内的摘要。
- `TELEGRAM_GROUP_AGENT_PROFILE_TOOLS=1` 允许使用获准成员的画像、关系与 Bot 来往。带入前复核成员身份，退出、离群或无法核实的成员会被排除。转发和定时任务不会自动带入这份资料。

群定时 Agent 默认只处理任务说明。若希望定时唤醒也参考同群近期文字，需同时开启
`TELEGRAM_GROUP_AGENT_SCHEDULE_TOOLS=1`、`TELEGRAM_GROUP_AGENT_CONTEXT=1` 和
`TELEGRAM_GROUP_AGENT_SCHEDULE_CONTEXT=1` 并重启。它使用同样的文字范围、成员退出和保留期，
默认不调用工具，不把上次任务输出再次送入模型；参照群历史生成的回复只发本群，不存入任务预览。
管理员可确认以 `用[get_group_info] ` 开头的定时任务说明；同时开启
`TELEGRAM_GROUP_AGENT_READ_TOOLS=1` 和 `TELEGRAM_GROUP_AGENT_SCHEDULE_READ=1` 后，
该任务仅能用原工具查询当前群的名称和人数。也可确认以 `用[web_search] ` 开头、后接固定关键词的任务；
需同时开启 `TELEGRAM_GROUP_AGENT_WEB_TOOLS=1` 和 `TELEGRAM_GROUP_AGENT_SCHEDULE_READ=1`，
沿用原群搜索开关和额度，每次仅搜一次，不抓正文，不会把群历史或模型改写的词发给搜索服务。
另开 `TELEGRAM_GROUP_AGENT_SCHEDULE_FILES=1` 和 `TELEGRAM_GROUP_AGENT_SANDBOX=1` 后，实名管理员可确认
`用[computer_do] {"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/sales.csv"}}`，
或指定 `data.chart`。只执行这项固定离线文件能力，使用原群额度和创建人的本群工作区；附件只回原群。
要立即运行上述固定文件能力，另开 `TELEGRAM_GROUP_AGENT_SANDBOX_FILE_PROPOSALS=1`，实名管理员发送
`/群电脑 提案 {"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/sales.csv"}}`，
再用 `/群电脑 确认` 回复这条预览。不开启模型自动运行或定时任务。
也可以 @ Bot 并用自然语言点名一个 `sandbox:inbox/xxx.csv` 和操作，例如「请把
`sandbox:inbox/sales.csv` 画成柱状图」。Agent 只能起草预览，仍需原管理员回复确认；不能更换路径或直接执行。
群入箱支持 TXT、MD、CSV、TSV、XLSX、PDF 和作为文档发送的 PNG/JPG，每次仅一份，不覆盖旧文件。

需要只读查询时，另设 `TELEGRAM_GROUP_AGENT_READ_TOOLS=1` 再重启。基础工具可查看当前群名称、人数，
以及已登记且仍在群里的成员资料（通过原生 Telegram 数字 ID 查询；不含加入时间、等级或最后发言）。
若同时开启上面的群文本上下文，Agent 也能用原有 `get_recent_group_messages` 查询当前消息之前
保存的纯文字，按 Telegram 用户 ID 或关键词过滤（最多 30 条）。读取范围与群上下文相同；
不开这两个开关就不提供历史工具。历史查询不读取其他 Bot 的消息、转发或附件。
以上均走原有群工具和审计，不开放成员列表、跨群查找、群管理或发送工具。

同时开启只读查询、群文本上下文和群记忆整理时，可通过原有 `search_group_memory` 搜索这一个 Bot
从本群授权成员文字中整理的日摘要。不读取旧的无 Bot 归属摘要、私聊、其他群、头像及附件。
查询会核实请求者及相关成员仍在群内；退出记忆、关闭权限、离群或无法核实的内容不会返回。
整理时也会核实成员，并分批处理，避免为查询大量调用 Telegram 接口。

### Telegram 群聊主动插话

默认关闭。只有显式设置 `TELEGRAM_GROUP_AGENT_ACTIVE_INTERJECTION=1` 且原群
Agent、群文本上下文和主动插话都启用，Bot 已确认群管理员身份并关闭隐私模式时，
才可能在已授权的群话题中插一句。复用原 QQ 的活动判定、提示词与发送结果记录，
在 Telegram 用原有限速发送单条文字；独立插话至少间隔 10 分钟，每群每天最多 3 条，
且不会超出群原有额度。不做冷场暖场或自动执行工具。

短会话需另设 `TELEGRAM_GROUP_AGENT_SHORT_CONVERSATION=1`，并开启群主动发言和短会话配置。
Bot 确认发出正文后，群成员可以不 @ 继续接话，使用与 QQ 相同的消息合批和续聊提示词。
Telegram 每次短会话最多自动接一句，与主动插话共享每日额度和原生限流。
