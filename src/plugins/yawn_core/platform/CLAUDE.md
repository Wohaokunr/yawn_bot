# platform — 平台无关身份与消息

QQ 与 Telegram 共用的身份和文本消息模型。身份是「平台 + 身份种类 + 平台内 ID」：
同一平台的用户号和群号不是同一个身份，两个平台上相同的数字也不是同一个人。
不做跨平台绑定。

本目录包含共享模型和 QQ 适配边界。不接 Telegram 适配器，不改业务 handler。
用户和群表上的落点在 `data_models`：内部主键仍是原来的整数，跨平台身份是
`platform` + `platform_id`。

## 文件

| 文件 | 职责 |
|---|---|
| `identity.py` | `Platform`、`IdentityKind`、`ChatIdentity` |
| `message.py` | `IncomingMessage`、`OutboundText`、`TextOutbound` |
| `qq.py` | OneBot V11 消息字段与上述模型的纯映射 |
| `command.py` | `CommandActor`（发送者和会话）与可信的 `GroupRole` |
| `event_access.py` | 按已注册事件类型获取命令上下文；QQ 的 owner/admin 映射到群管理角色 |

通用命令规则只读 `CommandActor` 的会话与角色。适配器必须显式注册事件类型；
未知事件不会因为伪装成同名字段而通过鉴权。超级管理员用平台内身份匹配，
功能开关用数据库内部主键匹配。QQ 继续使用原号；其他平台尚无身份映射时
不会回退到同号 QQ 记录。狼人杀和跑团仍只在 QQ 路由。

## 与 OneBot V11 的对照

入站用 `incoming_from_qq`。它接收已经取出的标量，不依赖 OneBot 事件类。

| OneBot 字段 | 模型 |
|---|---|
| 固定 | `Platform.QQ` |
| `PrivateMessageEvent.user_id` / `get_user_id()` | `sender` 与 `chat`：`IdentityKind.USER` |
| `GroupMessageEvent.user_id` | `sender`：`IdentityKind.USER` |
| `GroupMessageEvent.group_id` | `chat`：`IdentityKind.GROUP` |
| `message_id` | `IncomingMessage.message_id`（十进制字符串，负数和 0 原样保留） |
| `get_plaintext()` | `IncomingMessage.text`（允许空字符串，不裁剪） |
| `self_id` | 不进入本模型，那是机器人自己的 QQ |
| `sender.role` | 不进入 `IncomingMessage`；在命令边界映射成 `GroupRole` |

出站用 `qq_outbound_call`。它只描述调用，不发送。

| 模型 | OneBot API |
|---|---|
| `IdentityKind.USER` | `send_private_msg(user_id=..., message=text)` |
| `IdentityKind.GROUP` | `send_group_msg(group_id=..., message=text)` |

`TextOutbound.send_text` 是后续适配器要实现的最小文本发送接口。QQ 现有的
`send_private_msg` / `send_group_msg` 调用点仍留在原处。

平台内 ID 在模型里一律是字符串。`qq_user` / `qq_group` 只接受正整数，并写成
不带前导零的十进制。Telegram 群号可以是带负号的平台原生字符串；这种身份不能
映射成 QQ 发送调用。

## 成员记录、帮助和出站

- `presence_profile` 在适配器边界提供昵称、角色、头衔与群名。
  `record_presence` 按平台身份写入用户和群，再用内部主键更新成员关系。
  QQ 缺群名时才用收到事件的 Bot 查询；其他平台可直接从事件提供群名。
- `QQTextOutbound` 实现 `TextOutbound`，只向指定 QQ Bot、指定私聊或群聊发送纯文本。
  CQ 样式的输入也按字面发送。现有富媒体发送路径不变。
- 帮助在 QQ 上优先渲染图片，渲染失败时返回原有文本；其余平台默认文本。
  命令默认只声明支持 QQ，完成移植后应逐条扩展 `CommandSpec.platforms`，以免帮助推荐尚不可用的命令。
