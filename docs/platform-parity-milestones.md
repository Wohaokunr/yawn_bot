# QQ / Telegram 里程碑核验记录

以下记录索引已存在的离线入口测试、PR 检查和已知边界，避免把「关闭议题」误写为百分百平台对等。没有使用生产数据库或真实账号；历史议题若未保留人工运行的截图或记录，不在此追认。实时范围以[对等矩阵和剩余缺口](platform-parity.md)为准。

| 里程碑 | 避免回归的验收场景 | 现有离线证据与边界 |
|---|---|---|
| M4 平台附件与私聊文本 | 同实例走原 Agent 工具结构；附件类型和账号/群域仍隔离，缺模型时可恢复 | [附件限额](../tests/test_platform_media_preflight.py)、[真实私聊分派](../tests/test_telegram_private_pilot_dispatch.py)、[工具视图和撤权](../tests/test_telegram_configured_tool_contract.py)。QQ 的私聊权限没有改用 Telegram 的账号。 |
| M5 多模态 | 文档/相册进入原回合；语音按原生消息发，失败与超限本地提示 | [文档相册](../tests/test_telegram_private_document_album.py)、[原生语音](../tests/test_telegram_generated_voice_delivery.py)、[私聊发回附件](../tests/test_telegram_private_outbound_pilot.py)。不放宽 Telegram 上传下载限制。 |
| M6 排版和表情 | 文字分段不破坏格式，批准的素材用各自平台方式发送 | [排版](../tests/test_telegram_markdown_outbound.py)、[私聊收图与审核](../tests/test_telegram_private_sticker_intake.py)、[本群发一条表情](../tests/test_telegram_group_media_computer_ports.py)。Telegram 发图片或动图，不宣称原生贴纸包。 |
| M7 虚拟电脑 | 私聊按本人批准使用隔离工作区和离线 runner，群里不能继承私聊存储或执行许可；原沙箱若限管理员，只认 Telegram 当前群实时身份 | [隔离执行与产物](../tests/test_telegram_private_computer_execution.py)、[群文件列表、删除和原始附件入箱](../tests/test_telegram_group_media_computer_ports.py)。群内可另启用 `TELEGRAM_GROUP_AGENT_SANDBOX_PYTHON`，由实名管理员明确提交代码片段，复用 QQ 执行与限额，无网络、Shell 和自动执行。 |
| M8 群工具与主动发言 | 原提示词触发群回应；真实工具入口、身份和限流在同群生效 | [注册群入口](../tests/test_telegram_group_agent_dialogue.py)、[共享群工具](../tests/test_telegram_group_capability_layer.py)、[群发言节流](../tests/test_telegram_outbound_pacer.py)。启动自检没通过时不启用群 Agent。 |
| M9 周边与群管 | 已 /start 的原本人经确认才能做本群代办；转述与文件都不能跨 Bot | [资格开通和撤权](../tests/test_telegram_private_start.py)、[群管](../tests/test_telegram_group_manage.py)、[转述/文档/共享记忆](../tests/test_telegram_private_relay.py)。模拟 Telegram 传输，不发送真实群消息。 |
| M10 配置与验收（开放） | 逐项开关、一次性码、差异登记和 QQ 回归 | [DeepSeek 平台分流](../tests/test_telegram_deepseek_dialogue.py)、[本人空间登录](../tests/test_telegram_web_login.py)、[平台开关](../webui/src/telegram-capabilities.test.tsx)、[双平台隐私契约](../tests/test_platform_parity_agent_privacy.py)。必须以 [#197](https://github.com/Wohaokunr/yawn_bot/issues/197) 的逐行核验为准，当前索引不替代终验。 |

已核实的既有整合版本：[A 的 GitHub CI](https://github.com/Wohaokunr/yawn_bot/actions/runs/47979847884)，[B 的 GitHub CI](https://github.com/Wohaokunr/yawn_bot/actions/runs/47980156711)。它们不是后续修改的 CI；新提交必须重新对照对应测试。


## #197 重点验收：工具委派和定时 Agent

这两项均是**本地候选分支的部分对等**，不是主分支已上线能力。平台行为与缺口以[对等矩阵](platform-parity.md)为准。下面的例子只作为同一验收包的复验入口。

### 通用工具委派

本人在 Telegram 私聊预览后确认，单任务和项目成员使用同一个 QQ worker（`private_worker._run_worker`），项目沿用 `private_tasks.advance_record_project` 的依赖规则和全局/本人并发额度。比如「后台用工具[toolbox,schedules] 复核换算和时间：12 公里，15 分钟后」可以换算和预览时间，但不会创建提醒。电脑状态工具只返回本人隔离工作区是否可用。 即时单任务也可明确写「后台用工具[todos] 整理待办：按紧急程度列出」，或显式加 `toolbox`。与定时 Agent 共用本人未完成待办的原 QQ 排序视图，最多十条、只读，只有本人可用结果命令查看；不支持用待办结果继续派任务。 项目也可仅给指定成员授权 `todos`（可同时明确加 `toolbox`），后续只接收其成果，项目不联网。本人亦可明确指定单个 inbox 文本附件，由原 QQ 读取器将前 4000 字交给同一 worker，不写入或运行代码。项目也可给无依赖成员填 `file_ref` 指定一份文本附件；原 QQ 调度只传后续所需的成员成果，不传原始文件，含文件项目不联网。私聊单任务和指定项目成员可分别确认固定搜索词，由原 QQ 搜索一次，不打开网页。 即时单任务也可明确用「后台用工具[web_fetch] 摘要：公开网址」确认一个网址，沿用 QQ 的网页正文抓取、网址校验、开关和同一额度，只读首段，不访问其它链接。 项目也可给指定成员写 `tools:["web_fetch"]` 和 `target` 网址；依赖成员只接收成果，含待办或附件的项目不能联网。也接受 QQ 原项目工具族名称：`tools:["web"]` 必须附一个 `query` 或 `target`，`tools:["computer"]` 必须附一个无依赖成员自己的 `file_ref`。仍在确认预览显示实际操作，不额外授权其他联网工具或程序执行。搜索、工作区相关结果只在原私聊查看，不能拿去续做。即时任务也可在已获本人电脑执行授权时用原 `computer_do` 的 `data.chart` 或 `doc.csv_to_xlsx` 处理指定 inbox CSV；确认固定参数后在原离线电脑运行一次，生成全新文件。本人用「结果」可查路径和领取命令，再用 `/后台任务 附件 t1` 将这一次产出的原文件发回同一私聊；领取时核对文件未被替换、虚拟电脑授权仍有效。不会自动上传或重发。确认命令末尾加「通知」是手动发起任务的状态通知，不是定时 Agent。即时文字单任务可复用 QQ 的一次追问：`/后台任务 结果 t1` 在本人私聊展示问题，`/后台任务 回答 t1 内容` 恢复原 worker 上下文；沿用原工具授权、不另扣额度，不把上下文或回答写入任务记录。带工作区状态权限的任务在补充和查询时还要重新核验，模型不能从其他任务读取相关结果。项目和定时 Agent 不开放追问。即时文字单任务还能用原 QQ 进度工具更新步骤计数；只有本人用「结果」查询时才显示计数，不存进度正文、不主动推送，项目仍单独显示成员进度。[原生确认、跨 Bot 隔离与共享并发](../tests/test_telegram_private_background_tasks.py)。

即时后台之外，项目也可在一次原生确认中指定两个依赖成员：转换成员明确指定一个 inbox CSV，图表成员只能读取该直接依赖刚生成且未变更的 XLSX。沿用原 QQ 项目调度、并发额度、文件能力与成果字段，不能指定下游路径或与联网成员混用。示例（JSON 为单行）：

```text
后台项目：[{"name":"转换","goal":"制作表格","tools":["computer"],"file_kit":{"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/sales.csv"}}},{"name":"作图","goal":"制作图表","tools":["computer"],"depends_on":["转换"],"file_kit":{"capability":"data.chart","args":{"y":["sales"]},"from":"转换"}}]
制作销售表和图表
```

私聊也可以在 QQ 调度中预先指定固定 CSV 和参数，例如：

```text
/提醒 到点委派[computer_do] 报表 | 一次 2099-01-02 08:00 | {"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/sales.csv"}}
```

在到点时仍需原私聊工作区和执行授权，消耗同一后台任务额度；只向登记的本人私聊发送经核验的新文件。发件状态不明时不重复上传。要换能力或参数，必须取消后重新安排。

群聊由实名管理员使用原 Agent 定时任务确认入口，任务说明为 `用[computer_do] {"capability":"doc.csv_to_xlsx","args":{"path":"sandbox:inbox/sales.csv"}}`。需启用群定时任务、`TELEGRAM_GROUP_AGENT_SCHEDULE_FILES=1` 和 `TELEGRAM_GROUP_AGENT_SANDBOX=1`，并由管理员在同一群的个人隔离工作区先入箱 CSV。到点仍需当前群、Bot、管理员和调度租约一致；用原群沙箱额度，只运行原文件能力。文档只发该群，不读取私聊或 QQ 文件，也不重复发送状态不明的附件。

### 定时 Agent

用 `/提醒 到点委派[toolbox] 换算 | 一次 2099-01-02 08:00 | 把 12 公里换算为米` 创建一次定时任务。到点由 `private_schedule.collect_due` 推进，使用原 QQ worker 和小工具箱，结果仅发回创建任务的本人私聊。普通的「到点摘要」用原 QQ 定时提示词，只处理所附原文。也可明确写 `/提醒 到点委派[todos] 待办复盘 | 每天 2099-01-02 08:00 | 列出最紧急的未完成事项`。到点沿用即时任务与项目成员的同一个 QQ worker 工具入口，读取本人待办的 QQ 排序视图，最多十条，只回复本人；不读已完成条目、日程提醒或别人的待办，也不开放修改。需在同一次任务里读取待办并计算时，可明确授权 `到点委派[todos,toolbox]`；旧任务不会因重复创建自动升级。若取消待办授权，待办结果不会发出。待办库未开启、读取失败或模型跳过读取时只发原文兜底，不能当「没有待办」；授权范围可在本人提醒列表中复查。另有明确授权的 `到点委派[web_search]`，每次只使用本人选定的固定词调用 QQ 搜索，同一私聊搜索额度，不打开网页；普通改内容不能改变已确认的搜索词。本人也可在「到点委派[web_fetch]」中填写一个公开网址，每次只由原 QQ 网页读取工具获取该页首段，计入同一联网额度；不打开其他链接，普通改内容不能换地址。停用网页读取后只回落为本人普通提醒。也可用 `/提醒 到点委派[computer_files] 摘要 | 一次 2099-01-02 08:00 | sandbox:inbox/example.txt` 明示授权同一个 QQ worker 只读一份本人附件届时的前 4000 字。必须开启私聊工作区权限；不联网、不执行文件里的指令，撤权后不发送摘要，普通改内容也不能换文件。私聊到点回合不能自设或修改提醒、读取聊天历史、执行电脑任务或对其它聊天发消息。改期、改内容或撤权会抑制已不适用的旧结果。用 `/提醒 改内容 1 | 新目标` 只改目标，沿用 QQ 的内容检查，不改已有时间、暂停状态或工具授权。原文兜底不绕过同一权限检查。[到点触发、回执和撤权测试](../tests/test_telegram_private_reminder_delivery.py)。

群定时用 QQ 原任务表和调度器；管理员原生回复预览确认，唤醒到同 Bot 同群。默认只处理任务说明；可单独开启同群近期文字。明确确认的 `用[get_group_info]` 任务可在另开的定时只读权限下只查本群名称和人数。 明确确认的 `用[list_group_admins]` 复用原群管理员查询，只返回本群已授权、非匿名的真实成员；结果只回同群，不写进回执摘要。也可确认 `用[web_search]` 固定词，只使用原 QQ 搜索一次；或确认 `用[web_fetch]` 加一个公开网址，复用原 QQ 网页工具读首段，不跟随链接。重新核验权限，结果只留在原群，不进回执摘要。[群里的确认与实际唤醒](../tests/test_telegram_group_agent_schedule.py)、[原工具的授权与撤销](../tests/test_telegram_group_schedule_wake.py)。

以上是可复验的隔离测试入口。没有补记历史真实账号的人工验收，也没有为本次执行真实环境测试；整体 #197 仍开放。

## 2026-12-08 回查 M4–M10

本轮从已合并的 [95d73ee](https://github.com/Wohaokunr/yawn_bot/commit/95d73ee48540b5b83943b3706aeddca4a543b5ef) 出发，按上述各阶段的场景补跑合成验收。重点核对 QQ 原目录、后台 worker 和群收件箱未退化，同时核对 Telegram 已注册入口、原生发送与当前 Bot/账号/群的边界。只报告这一次实际运行，不追填旧里程碑关闭当日的人工验收。真实环境验证按所有者决定不做；没有接入真实 Bot、生产数据库或部署。

剩余缺口列在[对等矩阵](platform-parity.md)，而不是视为新批准的差异：当前无整行 ❌，但仍有 31 个 🟡。例如通用后台任务和任意项目成员未开放；群虚拟电脑只开放注明的隔离文件动作与管理员明确提交的离线单次 Python，不开放 Shell 或通用执行；表情收藏、定时 Agent、跨群历史检索也未完全对等。无 ❌、GitHub CI 成功和历史 issue 已关闭，都不能替代这些未覆盖功能的判断。因此本轮保留 [#197](https://github.com/Wohaokunr/yawn_bot/issues/197)，不把路线图 36/37 标成 37/37。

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


## 2026-12-09 合包回归（北京时间）

在恢复后的本地代码 `802f0c4` 上统一验证新接入的私聊待办、提醒、倒数日、回复长度、笔记、心情以及群成员授权复核。Telegram 私聊、群入口与双平台契约的组合测试 **545 通过、1 跳过**；另跑直接覆盖原 QQ 私聊整理和定时规则的 4 个测试文件，**66 通过**。本轮改动的 Python 文件通过 Ruff，改动的源码通过 Pyright。

这是隔离测试，不是 GitHub 上该提交的 CI，也不追认为 M4–M10 关闭当天的记录。矩阵仍有 **31 行部分对等、0 行整行未做**。本轮没有新增获准差异，尚未交付或关闭 #197。群内文档之外的虚拟电脑能力、后台通用委派、表情管理、定时 Agent 和部分群历史访问仍有未完成行为；以矩阵的逐行边界为准。

```bash
export ENVIRONMENT=prod LOCALSTORE_USE_CWD=true RPG_AI_ENABLED=false WW_AI_ENABLED=false
uv run --python 3.10 pytest -q tests/test_platform_parity_*.py tests/test_telegram_private_*.py \
  tests/test_telegram_{group_agent_read_tools,group_capture,group_agent_dialogue,group_capability_layer,outbound_pacer}.py \
  tests/test_{bound_private_reminder_record,reminder,agent_schedule,private_tool_catalog,dual_platform_smoke,platform_capabilities}.py
uv run --python 3.10 pytest -q \
  tests/test_{private_agent_v2,agent_review_regressions,schedule_bridge,scoped_schedule_preview}.py
```

## 2026-12-09 合包复验：任务、定时与既有入口（北京时间）

在未推送的本地提交 `b252fb0` 上重新执行 M4–M10 选定的 Python 组合，**356 通过、1 跳过、0 失败**。本轮新增跨场景核对：私聊后台单任务与项目使用同一 QQ worker 工具绑定，撤权后不可调用工作区状态；到点委派仅对本人明确指定的文字目标开放，默认无工具，只有明确选择的小工具箱可用。测试同时覆盖双平台账号隔离、原 QQ 私聊回合、群提醒、群文件隔离和 WebUI 后端的平台筛选。测试使用隔离数据和模拟传输，未重跑前端测试、未做真实环境测试，未将跳过计为通过。

矩阵仍是 **31 行部分对等、0 行整行未做**。这次复验不替代完整 QQ 回归、GitHub CI 或未覆盖能力验收，不将新缺口登记成已接受差异；#197 保持开放。

```bash
export ENVIRONMENT=prod LOCALSTORE_USE_CWD=true RPG_AI_ENABLED=false WW_AI_ENABLED=false
uv run --python 3.10 python -m pytest -q --tb=short \
  tests/test_{dual_platform_smoke,platform_parity_matrix,platform_parity_agent_privacy,platform_media_preflight,private_agent_multi,private_agent_one_voice,agent_sandbox_inbox,private_tool_catalog}.py \
  tests/test_telegram_{configured_tool_contract,private_document_album,generated_voice_delivery,markdown_outbound,private_sticker_intake,group_media_computer_ports,group_agent_dialogue,group_capability_layer,outbound_pacer,private_start,group_manage,private_relay,deepseek_dialogue,web_login,configuration,group_affinity_acceptance,private_background_tasks,private_read_views,private_reminder_create,private_reminder_delivery,group_agent_schedule,private_computer_execution}.py \
  tests/test_webui_{agent_platform,agent_audit_platform}.py
```

## 2026-12-10 首轮合包复验（北京时间）

在本地代码 `8558cdd` 上执行全部 Telegram Python 测试、双平台契约和所列 QQ 关键回归：**1,184 通过、1 跳过、0 失败**（292.85 秒）。跳过的是需要可选 `rlottie` / `ffmpeg` 的动画贴纸测试。整仓 Ruff、Pyright、Python 编译、仓库内容和累计 diff 空白检查通过。该提交的 68 个本地提交可从已合并的主分支基线完整恢复，独立恢复得到相同提交、相同文件树和干净工作区。

没有推送或运行该提交的 GitHub CI，没有接入真实账号、重跑前端或声称完成全部 QQ 回归。[路线图 #152][roadmap] 的编号任务为 **36/37**；另有四条顶层标准待验收。矩阵继续保留 **31 行部分对等、0 行整行未做**；未补齐的能力未当作获准差异，[#197][parity] 保持开放。

```bash
export ENVIRONMENT=prod LOCALSTORE_USE_CWD=true RPG_AI_ENABLED=false WW_AI_ENABLED=false
PYTHONPATH=. uv run --python 3.10 python -m pytest -q --tb=short -rs \
  tests/test_telegram*.py tests/test_platform_parity_*.py \
  tests/test_private_agent_one_voice.py tests/test_private_agent_multi.py \
  tests/test_private_agent_v2.py tests/test_private_turn_taking_team.py \
  tests/test_private_tool_catalog.py tests/test_agent_schedule.py \
  tests/test_schedule_bridge.py tests/test_scoped_schedule_preview.py
```

## 2026-12-10 最新合包复验（北京时间）

在本地代码 `2a20ab6` 用上一节命令重跑同一组 Telegram、双平台契约和所列 QQ 回归：**1,201 通过、1 跳过、0 失败**（305.48 秒）。唯一跳过项仍是缺少可选解码组件的动画贴纸测试。新增覆盖私聊定时读取指定附件、即时和项目待办读取、项目附件、群定时搜索，以及相关撤权和结果归属。按现行 CI 路径执行的 Ruff、Pyright、编译、仓库卫生及累计差异空白检查均通过。

本次是离线复验，不是 GitHub CI、真实环境验收或 QQ 全量回归。仍未推送，[`#197`][parity] 保持开放，矩阵仍为 31 行部分对等、0 行整行未做。该分支改动了 CI 工作流；按主分支现行策略，合包 PR 不依赖工作流自动合并，待准确提交的要求检查通过后走正常合并流程。

## 2026-12-10 按 CI Python fast 范围复验（北京时间）

本地代码 `282cb8b` 以 CI 的 Python fast 范围运行（不含构建后的 SPA 测试）：**3,701 通过、2 跳过、6 失败、2 个准备阶段错误**（506.37 秒）。其中五条番茄测试受本地 SOCKS 代理配置影响，只在重试命令中清除代理配置后均通过，没有修改仓库依赖。其余三条停在创建本地 Unix socket；同一环境在主分支 `9a6a9b25` 也复现相同权限错误。

这不是一次全绿运行，不跳过或修改有关测试；对应三条仍需要允许本地 Unix socket 的 CI 执行。在 `282cb8b` 的 Telegram 后台与定时相关选定套件，另有 **124 通过、0 失败**。截至本记录，未推送、无远端 CI，[`#197`][parity] 仍开放。

[roadmap]: https://github.com/Wohaokunr/yawn_bot/issues/152
[parity]: https://github.com/Wohaokunr/yawn_bot/issues/197
