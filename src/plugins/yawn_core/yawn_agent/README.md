# Yawn Agent 维护地图

插件入口 [__init__.py](__init__.py) 从 [adapters/registry.py](adapters/registry.py) 逐个安装适配器。根目录的 `command_definitions.py` 由核心命令目录按约定查找。

## 从一条消息开始

| 场景 | 平台入口 | 共用逻辑 |
| --- | --- | --- |
| QQ 群消息 | `adapters/qq/agent.py`、`message_parser.py` | `group/messages.py` 负责消息结构和隐私过滤，`group/turn_intake.py` 整形后进入群队列 |
| Telegram 群消息 | `adapters/telegram/group/dialogue.py` | `group/native_text.py` 接收平台提供的授权、上下文、工具和发送操作 |
| 群聊生成回复 | 两种入口构造 `DialogueTurn` | `group/dialogue.py` 的 `run_turn` 执行工具循环。上下文、提示词、工具分别在 `context/`、`prompts/`、`tools/` |
| 回复投递 | QQ 的 `delivery.py` 负责消息段和临时文件，Telegram 的 `group/messages.py` 负责原生回复和回执校验 | `speech/text.py` 处理纯文本，`speech/delivery.py` 控制分条、合并和中断，`speech/receipt.py` 定义投递结果 |
| 私聊 | QQ 由 `adapters/qq/integration.py` 注册私聊处理器。Telegram 由外层 [yawn_telegram_ai_chat.py](../../yawn_telegram_ai_chat.py) 接入 `adapters/telegram/private/pilot_bootstrap.py` | `private/` 包含 QQ 主回合和可复用的工具、任务、子任务执行器。Telegram 通过 `private/text_pilot.py` 在授权范围内调用这些能力 |
| 记忆 | 平台检查成员身份、群授权、Bot 和数据范围 | `memory/` 负责整理、召回、删除和共享规则。Telegram 的留存和接收者校验见 `adapters/telegram/group/retention.py` |

Telegram 私聊改后台项目的格式、依赖或资源声明，先看 `adapters/telegram/private/task_policy.py`。改队列、确认、续跑或结果展示，看同目录的 `background_tasks.py`。群聊和私聊使用相同的 `adapters/telegram/file_grants.py` 校验文件参数。声明的资源范围只表示任务需要什么，执行和投递仍要复核当前授权。

## 接入其他平台

1. 先在核心 [platform/identity.py](../platform/identity.py)、[platform/runtime.py](../platform/runtime.py) 和 [yawn_runtime.py](../../../yawn_runtime.py) 接入平台标识、用户与群映射、部署开关和 Bot 连接。不同平台的同号用户不能共用身份。定时任务只领取已启用平台的群。
2. 在 `adapters/<平台>/integration.py` 实现 `install()` 并登记一个 `AgentAdapter`。只实现实际支持的能力。原生群文本可从 [NativeTextPlatform](group/native_text.py) 接入，提供模型作用域、唤醒权限、当前成员检查和发送函数。只开放已绑定且授权的工具。
3. 需要私聊提醒或主动提议时，分别提供 `reminders`、`offers`。由 [private/jobs.py](private/jobs.py) 统一调度。回调只从本平台选择 Bot，按当前会话重新检查开关和授权。
4. 需要群定时任务时，声明不与其他平台重叠的 `schedule_sources` 和 `resolve_schedule`。解析器检查群、创建者和 Bot 后返回 [ScheduleRoute](schedule/execution.py)，不能绑定时返回 `None`。投递函数只携带有效地址和不可变快照，不依赖已提交的 ORM 会话。默认要求有效租约。QQ 现有来源允许手动执行。
5. 补上平台入口回归。最低覆盖同号身份隔离、禁用、撤权、重复或未知回执。模拟第三个平台的领取和投递示例见 [test_agent_schedule.py](../../../../tests/test_agent_schedule.py)。

当前 QQ 富消息、部分管理工具和 Telegram 的记忆授权各有平台约束。新平台复用前应先检查这些能力涉及的身份、权限和存储范围。
