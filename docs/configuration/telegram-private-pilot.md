# Telegram 私聊文字试点

默认不注册试点处理器。仅在隔离环境、确认参与者同意并核对其数据库映射后，操作者才可在启动进程的环境中明确设置：

- `YAWN_TELEGRAM_PRIVATE_PILOT=1`
- `YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT`：逗号分隔的 `Bot ID:Telegram 用户 ID:数据库 user_id` 三元组（无空格，最多 64 条）。数据库记录必须已存在且明确属于 Telegram。

空名单、无效格式或同一 Bot/用户的冲突映射不会开启试点。既有私聊 Agent 和自动回复开关、Telegram 的 `ai_chat` 权限仍生效。该名单不读取或继承 WebUI 访客凭证、群权限或 QQ 身份；原有 `/对话` 路由优先。

试点把获准的私聊当前文本和隔离的短期会话发送到实例现有的 `core_chat` 模型，仅提供已审计的文字工具。不启用提醒调度、持久记忆、文件或电脑权限。停止试点时移除启用变量并重启服务。

可选：设置 `YAWN_TELEGRAM_PRIVATE_PILOT_AGENDA_ROOT` 为既有的服务专用目录（绝对路径、不可包含符号链接），才启用 `/我的日程`。命令只读取当前 Telegram 账户的待办和提醒，不把日程内容发给模型，不会创建、修改或发送定时提醒，也不读取 QQ 日程。未设置或目录无效时，不接管这条命令。

可选：设置 `YAWN_TELEGRAM_PRIVATE_PILOT_PROFILE_ROOT` 为既有、仅服务可写的专用目录（绝对路径、不可包含符号链接）。试点只读当前获准的 Bot、Telegram 用户和数据库映射对应的预置资料。只有 `preferences.reply_length` 中的 `brief` 或 `detailed` 能影响模型：分别转换为固定的简洁或详尽提示，而不是转发资料中的自由文本。缺少或无效的目录、记录或偏好使用默认回复风格。不读取 QQ 资料、不修改偏好，也不自动保存聊天记忆。
