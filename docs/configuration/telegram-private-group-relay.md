# 从 Telegram 私聊转告到绑定群

这个功能默认关闭。服务先按原方式开通 Telegram 私聊 Agent，配置 Bot 和用户的确切映射，要求私聊 /start（`YAWN_TELEGRAM_PRIVATE_REQUIRE_START=1`）；群端须已绑定同一个 Bot，通过隐私模式关闭和 Bot 管理员启动自检，并开启群 Agent 对话。再单独设置 `YAWN_TELEGRAM_PRIVATE_PILOT_GROUP_RELAY=1`。

1. 在这个 Bot 的 Telegram 私聊发送 `/转告到群 这周五记得带书`。
2. 私聊预览会完整显示目标群、发送署名和正文。确认送出时，**回复这条 Bot 预览**并发送 `/确认转告`，取消时回复 `/取消转告`。过期或重开预览后须引用新的预览。
3. 本人和 Bot 都必须是此群的当前管理员；本人须已允许群 Agent，群的 `enabled`、`private_enabled`、`allow_relay` 策略必须允许。发送前再次核对。无法确认发送结果时不会自动重新发。

只发到同一 Bot 已绑定的群，命令不接受任意群号。只发送核准的正文，不复制私聊历史或记忆，不收集群内回复。沿用原协作内容校验和额度；Telegram 的确认和次数不使用 QQ 状态，服务重启会清空待确认预览和本进程计数。操作审计存结果和消息编号，不存私聊草稿。
