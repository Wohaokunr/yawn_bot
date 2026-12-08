# QQ / Telegram 里程碑核验记录

以下记录索引已存在的离线入口测试、PR 检查和已知边界，避免把「关闭议题」误写为百分百平台对等。没有使用生产数据库或真实账号；历史议题若未保留人工运行的截图或记录，不在此追认。实时范围以[对等矩阵和剩余缺口](platform-parity.md)为准。

| 里程碑 | 避免回归的验收场景 | 现有离线证据与边界 |
|---|---|---|
| M4 平台附件与私聊文本 | 同实例走原 Agent 工具结构；附件类型和账号/群域仍隔离，缺模型时可恢复 | [附件限额](../tests/test_platform_media_preflight.py)、[真实私聊分派](../tests/test_telegram_private_pilot_dispatch.py)、[工具视图和撤权](../tests/test_telegram_configured_tool_contract.py)。QQ 的私聊权限没有改用 Telegram 的账号。 |
| M5 多模态 | 文档/相册进入原回合；语音按原生消息发，失败与超限本地提示 | [文档相册](../tests/test_telegram_private_document_album.py)、[原生语音](../tests/test_telegram_generated_voice_delivery.py)、[私聊发回附件](../tests/test_telegram_private_outbound_pilot.py)。不放宽 Telegram 上传下载限制。 |
| M6 排版和表情 | 文字分段不破坏格式，批准的素材用各自平台方式发送 | [排版](../tests/test_telegram_markdown_outbound.py)、[私聊收图与审核](../tests/test_telegram_private_sticker_intake.py)、[本群发一条表情](../tests/test_telegram_group_media_computer_ports.py)。Telegram 发图片或动图，不宣称原生贴纸包。 |
| M7 虚拟电脑 | 私聊按本人批准使用隔离工作区和离线 runner，群里不能继承私聊存储或执行许可 | [隔离执行与产物](../tests/test_telegram_private_computer_execution.py)、[群文件列表、删除和原始附件入箱](../tests/test_telegram_group_media_computer_ports.py)。不提供群 Shell 或随意执行。 |
| M8 群工具与主动发言 | 原提示词触发群回应；真实工具入口、身份和限流在同群生效 | [注册群入口](../tests/test_telegram_group_agent_dialogue.py)、[共享群工具](../tests/test_telegram_group_capability_layer.py)、[群发言节流](../tests/test_telegram_outbound_pacer.py)。启动自检没通过时不启用群 Agent。 |
| M9 周边与群管 | 已 /start 的原本人经确认才能做本群代办；转述与文件都不能跨 Bot | [资格开通和撤权](../tests/test_telegram_private_start.py)、[群管](../tests/test_telegram_group_manage.py)、[转述/文档/共享记忆](../tests/test_telegram_private_relay.py)。模拟 Telegram 传输，不发送真实群消息。 |
| M10 配置与验收（开放） | 逐项开关、一次性码、差异登记和 QQ 回归 | [DeepSeek 平台分流](../tests/test_telegram_deepseek_dialogue.py)、[本人空间登录](../tests/test_telegram_web_login.py)、[平台开关](../webui/src/telegram-capabilities.test.tsx)、[双平台隐私契约](../tests/test_platform_parity_agent_privacy.py)。必须以 [#197](https://github.com/Wohaokunr/yawn_bot/issues/197) 的逐行核验为准，当前索引不替代终验。 |

已核实的既有整合版本：[A 的 GitHub CI](https://github.com/Wohaokunr/yawn_bot/actions/runs/47979847884)，[B 的 GitHub CI](https://github.com/Wohaokunr/yawn_bot/actions/runs/47980156711)。它们不是后续修改的 CI；新提交必须重新对照对应测试。


## 2026-12-08 回查 M4–M10

本轮从已合并的 [95d73ee](https://github.com/Wohaokunr/yawn_bot/commit/95d73ee48540b5b83943b3706aeddca4a543b5ef) 出发，按上述各阶段的场景补跑合成验收。重点核对 QQ 原目录、后台 worker 和群收件箱未退化，同时核对 Telegram 已注册入口、原生发送与当前 Bot/账号/群的边界。只报告这一次实际运行，不追填旧里程碑关闭当日的人工验收。真实环境验证按所有者决定不做；没有接入真实 Bot、生产数据库或部署。

剩余缺口列在[对等矩阵](platform-parity.md)，而不是视为新批准的差异：当前无整行 ❌，但仍有 31 个 🟡。例如通用后台任务和任意项目成员未开放；群虚拟电脑仅开放注明的隔离文件动作，未开放运行程序；表情收藏、定时 Agent、跨群历史检索也未完全对等。无 ❌、GitHub CI 成功和历史 issue 已关闭，都不能替代这些未覆盖功能的判断。因此本轮保留 [#197](https://github.com/Wohaokunr/yawn_bot/issues/197)，不把路线图 36/37 标成 37/37。

**本轮结果：** Python 双平台选定回归 295 通过、1 跳过（测试所需的可选贴纸解码组件未安装）；WebUI 69 个测试文件、572 项通过。覆盖的是下列套件，不等于完整的 QQ 全量或历史真实环境验收。本 PR 的整仓检查以 GitHub CI 为准。

### 本轮复跑命令

在仓库根目录，用隔离数据和模拟传输执行：

```bash
ENVIRONMENT=prod LOCALSTORE_USE_CWD=true RPG_AI_ENABLED=false WW_AI_ENABLED=false \
  uv run --python 3.10 pytest -q \
  tests/test_{dual_platform_smoke,platform_parity_matrix,platform_parity_agent_privacy,platform_media_preflight,private_agent_multi,private_agent_one_voice,agent_sandbox_inbox}.py \
  tests/test_telegram_{configured_tool_contract,private_document_album,generated_voice_delivery,markdown_outbound,private_sticker_intake,private_computer_execution,group_media_computer_ports,group_agent_dialogue,group_capability_layer,outbound_pacer,private_start,group_manage,private_relay,deepseek_dialogue,web_login,configuration,group_affinity_acceptance,private_background_tasks,private_read_views,private_reminder_create,private_reminder_delivery}.py \
  tests/test_webui_{agent_platform,agent_audit_platform}.py
(cd webui && npm test -- --run)
```
