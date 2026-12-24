import { App as AntApp, Button, Form, InputNumber, Segmented, Select, Spin, Switch } from "antd";
import { useRef, useState } from "react";
import { api, ApiError } from "../api";
import {
  DraftDiffModal,
  QueryErrorAlert,
  SaveStatus,
  ServerDraftUpdateAlert,
  useApiQuery,
  useDraftSafeServerData,
  useUnsavedChanges,
} from "../shared";
import type { AgentConfig } from "../types";
import { useAgentPhone } from "../agent-workspace/AgentSheet";
import { ConfigTransferBar } from "../agent-workspace/ConfigTransferBar";
import { VisionStatusCard } from "./VisionStatusCard";
import { type PortableAgentConfig, TOOL_PRESETS } from "../agent-workspace/config-transfer";

type ParticipationIntensity = "restrained" | "balanced" | "active" | "custom";

const PARTICIPATION_PRESETS: Record<Exclude<ParticipationIntensity, "custom">, { warmup: number; interject: number }> = {
  restrained: { warmup: 0.18, interject: 0.10 },
  balanced: { warmup: 0.35, interject: 0.25 },
  active: { warmup: 0.55, interject: 0.45 },
};

function participationIntensity(warmup: number, interject: number): ParticipationIntensity {
  const entry = Object.entries(PARTICIPATION_PRESETS).find(([, preset]) =>
    Math.abs(preset.warmup - warmup) < 0.001 && Math.abs(preset.interject - interject) < 0.001,
  );
  return (entry?.[0] as ParticipationIntensity | undefined) ?? "custom";
}

/**
 * 群级运行配置。``manager`` 为群管理员（个人账号）视图：不显示全站识图诊断，
 * “从其它群复制”只列他自己管理的群；可改的字段和运维一致。
 */
export function AgentConfigPanel({
  groupId,
  manager = false,
  platform = "qq",
  loadGroups,
}: {
  groupId: string;
  manager?: boolean;
  platform?: string;
  loadGroups?: (search: string, signal: AbortSignal) => Promise<Array<{ groupId: string; groupName: string | null }>>;
}): React.JSX.Element {
  const { message } = AntApp.useApp();
  const [form] = Form.useForm();
  const qq = platform === "qq";
  const phone = useAgentPhone();
  const [screen, setScreen] = useState("chat");
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [diffOpen, setDiffOpen] = useState(false);
  const base = useRef<AgentConfig | null>(null);
  const changes = (values: Record<string, unknown>) => Object.fromEntries(
    Object.entries(values).filter(([key, value]) =>
      JSON.stringify(value) !== JSON.stringify(base.current?.[key as keyof AgentConfig])),
  );

  const query = useApiQuery({
    queryKey: ["agent-config", groupId],
    fetcher: (signal) => api<AgentConfig>(`/agent/groups/${groupId}/config`, { signal }).then((r) => r.data),
    invalidation: { resources: ["agent_config"], scope: { groupId } },
  });
  const watchedProactiveEnabled = Form.useWatch("proactiveEnabled", form) as boolean | undefined;
  const watchedWarmupProbability = Form.useWatch("proactiveProbability", form) as number | undefined;
  const watchedInterjectProbability = Form.useWatch("proactiveActiveProbability", form) as number | undefined;
  const watchedAllowlist = Form.useWatch("toolAllowlist", form) as string[] | undefined;
  useUnsavedChanges(dirty);

  const serverState = useDraftSafeServerData(query.data, dirty, (value) => {
    form.setFieldsValue(value);
    base.current = value;
    setDirty(false);
  }, (value) => {
    // 保留自己改过的字段，其余字段跟随服务器，避免覆盖另一位管理员的修改。
    form.setFieldsValue({ ...value, ...changes(form.getFieldsValue()) });
    base.current = value;
  });

  const save = async (values: Record<string, unknown>) => {
    const updates = changes(values);
    if (!Object.keys(updates).length) {
      if (serverState.remoteUpdate) serverState.reloadRemote();
      else setDirty(false);
      return;
    }
    setSaving(true);
    try {
      const result = await api<AgentConfig>(`/agent/groups/${groupId}/config`, {
        method: "PATCH",
        body: JSON.stringify({ ...updates, version: base.current?.version ?? null }),
      });
      serverState.acceptServerData(result.data);
      message.success("Agent 配置已保存");
      query.reload();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        message.warning(`${error.message}。你的草稿仍然保留，请比较服务器新版本后再决定。`);
        query.reload();
      } else message.error((error as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const data = query.data;
  if (!data) return query.error ? <QueryErrorAlert error={query.error} onRetry={query.reload} /> : <Spin />;
  const limits = data.limits;
  const proactive = watchedProactiveEnabled ?? data.proactiveEnabled;
  const views = [
    ["chat", "聊天参与"],
    ...(proactive ? [["frequency", "主动参与"], ["probability", "参与概率"]] : []),
    ["memory", qq ? "记忆与媒体" : "消息留存"], ["tools", "工具权限"],
    ...(qq ? [["transfer", "复制与导入导出"]] : []),
  ];
  const current = views.some(([key]) => key === screen) ? screen : "chat";
  const hide = (...screens: string[]) => phone && !screens.includes(current);
  const intensity = participationIntensity(
    watchedWarmupProbability ?? data.proactiveProbability,
    watchedInterjectProbability ?? data.proactiveActiveProbability,
  );
  const setParticipationIntensity = (value: string | number): void => {
    const preset = PARTICIPATION_PRESETS[String(value) as Exclude<ParticipationIntensity, "custom">];
    if (!preset) return;
    form.setFieldsValue({
      proactiveProbability: preset.warmup,
      proactiveActiveProbability: preset.interject,
    });
    setDirty(true);
  };

  const applyDraft = (values: PortableAgentConfig, source: string): void => {
    form.setFieldsValue(values);
    setDirty(true);
    message.success(`已从${source}填入 ${Object.keys(values).length} 项，确认后点“保存配置”生效`);
  };
  const activeToolPreset = TOOL_PRESETS.find((preset) => {
    const current = [...(watchedAllowlist ?? data.toolAllowlist)].sort().join(",");
    return [...preset.tools].sort().join(",") === current;
  })?.key;
  const toolPreset = {
    "aria-label": "特权工具预设",
    value: activeToolPreset ?? "custom",
    onChange: (value: string | number) => {
      const preset = TOOL_PRESETS.find((item) => item.key === value);
      if (!preset) return;
      form.setFieldsValue({ toolAllowlist: preset.tools });
      setDirty(true);
    },
    options: [
      ...TOOL_PRESETS.map((preset) => ({ value: preset.key, label: preset.label })),
      { value: "custom", label: "自定义", disabled: true },
    ],
  };
  const submit = <Button type="primary" htmlType="submit" size="large" loading={saving} disabled={!dirty || !!serverState.remoteUpdate}>
    保存配置
  </Button>;

  return (
    <Form
      form={form}
      layout="vertical"
      onFinish={save}
      onFinishFailed={({ errorFields }) => {
        const field = errorFields[0]?.name[0];
        if (phone && field === "toolAllowlist") setScreen("tools");
      }}
      onValuesChange={() => setDirty(true)}
      className="agent-config-form"
    >
      <div className="agent-config-page agent-studio-page agent-studio-runtime">
        {serverState.remoteUpdate && (
          <ServerDraftUpdateAlert
            onKeep={serverState.keepDraft}
            onCompare={() => setDiffOpen(true)}
            onReload={serverState.reloadRemote}
          />
        )}
        <DraftDiffModal
          open={diffOpen}
          draft={form.getFieldsValue(true)}
          server={serverState.remoteUpdate}
          onClose={() => setDiffOpen(false)}
        />

        {phone && <div className="agent-config-toolbar">
          <Select aria-label="运行配置分类" value={current} onChange={setScreen}
            options={views.map(([value, label]) => ({ value, label }))} />
          {dirty && submit}
        </div>}
        <section className="agent-config-hero agent-studio-hero agent-config-floating" data-manager={manager}
          hidden={hide("transfer", ...(manager ? ["chat"] : []))}>
          <div className="agent-config-hero-copy" hidden={hide("transfer")}>
            <div className="agent-config-eyebrow">GROUP AGENT</div>
            <div className="agent-config-title-row">
              <div>
                <h2>群级运行配置</h2>
                <p>控制 Agent 在这个群里的响应方式、主动行为、记忆边界与管理能力。</p>
              </div>
              <div className="agent-config-title-actions">
                {phone ? <p>导入或复制只会填入草稿，保存后生效。导出包含当前修改，群总开关保持不变。</p>
                  : <SaveStatus dirty={dirty} saving={saving} />}
                {qq && <ConfigTransferBar groupId={groupId} getValues={() => form.getFieldsValue(true)} onApply={applyDraft} loadGroups={loadGroups} />}
              </div>
            </div>
            {manager && <div className="agent-config-metrics">
              <div className="agent-config-metric">
                <span>今日主动发言</span>
                <strong>{data.proactiveToday}<small> / {Math.min(data.dailyLimit, limits?.maxDaily ?? data.dailyLimit)}</small></strong>
              </div>
              <div className="agent-config-metric">
                <span>今日管理工具</span>
                <strong>{data.adminToolsToday}<small> / {data.adminToolDailyLimit}</small></strong>
              </div>
              <div className="agent-config-metric">
                <span>今日高风险工具</span>
                <strong>{data.criticalToolsToday}<small> / {data.criticalToolDailyLimit}</small></strong>
              </div>
              <div className="agent-config-metric agent-config-metric-wide">
                <span>配置范围</span>
                <strong>仅当前群</strong>
              </div>
            </div>}
          </div>

          {manager && <div className="agent-master-card" hidden={hide("chat")}>
            <div className="agent-master-copy">
              <div className="agent-master-label">总开关</div>
              <div className="agent-master-title">启用 Agent</div>
              <div className="agent-master-description">
                关闭后停止群聊响应、主动发言、短会话以及自动消息采集和记忆整理；子配置会保留。
              </div>
            </div>
            <Form.Item name="enabled" valuePropName="checked" noStyle>
              <Switch size="default" />
            </Form.Item>
          </div>}
        </section>

        <div className="agent-config-layout" hidden={phone && current === "transfer"}>
          <div className="agent-config-main">
            <section className="agent-config-section liquid-glass agent-config-floating" hidden={hide("chat")}>
              <div className="agent-config-section-head">
                <div>
                  <div className="agent-config-section-kicker">CONVERSATION</div>
                  <h3>聊天参与</h3>
                  <p>{qq ? "提及 Bot 可唤醒，其他触发条件可分别配置。" : "请先在平台连接中确认对话授权。自然续聊还需开启上下文和主动参与。"}</p>
                </div>
              </div>
              <div className="agent-config-grid agent-config-grid-2">
                <div className="agent-config-toggle-card">
                  <div>
                    <div className="agent-config-toggle-title">回复 Bot 时唤醒</div>
                    <div className="agent-config-toggle-help">把成员对 Bot 消息的回复视作一次明确呼叫。</div>
                  </div>
                  <Form.Item name="replyTriggerEnabled" valuePropName="checked" noStyle>
                    <Switch aria-label="回复 Bot 时唤醒" />
                  </Form.Item>
                </div>
                <div className="agent-config-toggle-card">
                  <div>
                    <div className="agent-config-toggle-title">叫名字也回应</div>
                    <div className="agent-config-toggle-help">不必 @，直接叫 Agent 名字或常用唤醒词也可以开始对话。</div>
                  </div>
                  <Form.Item name="explicitWakeupEnabled" valuePropName="checked" noStyle>
                    <Switch />
                  </Form.Item>
                </div>
                <div className="agent-config-toggle-card">
                  <div>
                    <div className="agent-config-toggle-title">自然续聊</div>
                    <div className="agent-config-toggle-help">Bot 回复后，可在同一话题中继续自然接话。</div>
                  </div>
                  <Form.Item name="shortConversationEnabled" valuePropName="checked" noStyle>
                    <Switch />
                  </Form.Item>
                </div>
                <div className="agent-config-toggle-card agent-config-toggle-card-featured">
                  <div>
                    <div className="agent-config-toggle-title">主动参与群聊</div>
                    <div className="agent-config-toggle-help">{qq ? "允许根据群聊上下文适时暖场或加入话题。" : "允许参与活跃话题和延续刚刚开始的对话。"}</div>
                  </div>
                  <Form.Item name="proactiveEnabled" valuePropName="checked" noStyle>
                    <Switch />
                  </Form.Item>
                </div>
              </div>
            </section>

            {proactive && <section className="agent-config-section liquid-glass agent-config-floating" hidden={hide("frequency", "probability")}>
              <div className="agent-config-section-head">
                <div>
                  <div className="agent-config-section-kicker">PARTICIPATION</div>
                  <h3>主动参与策略</h3>
                  <p hidden={hide("frequency")}>{limits ? "Telegram 只参与活跃话题。每日最多 " + limits.maxDaily + " 次，主动插话至少间隔 " + limits.minCooldown + " 分钟。" : "按群聊活跃程度选择暖场或加入正在进行的话题。"}</p>
                </div>
              </div>
              <div className="agent-config-frequency" hidden={hide("frequency")}>
              {qq && <div className="agent-config-toggle-card agent-config-toggle-card-featured">
                <div>
                  <div className="agent-config-toggle-title">参与强度</div>
                  <div className="agent-config-toggle-help">同时调整暖场和加入话题的积极程度。</div>
                </div>
                <Segmented
                  value={intensity}
                  onChange={setParticipationIntensity}
                  options={[
                    { value: "restrained", label: "克制" },
                    { value: "balanced", label: "平衡" },
                    { value: "active", label: "活跃" },
                    ...(intensity === "custom" ? [{ value: "custom", label: "自定义", disabled: true }] : []),
                  ]}
                />
              </div>}
              <div className="agent-config-toggle-card">
                <div>
                  <div className="agent-config-toggle-title">群聊活跃时也允许加入</div>
                  <div className="agent-config-toggle-help">关闭后不会主动加入群友正在进行的聊天。</div>
                </div>
                <Form.Item name="proactiveActiveEnabled" valuePropName="checked" noStyle>
                  <Switch />
                </Form.Item>
              </div>
              <div className="agent-config-grid agent-config-grid-3">
                {qq && <Form.Item name="idleThresholdMinutes" label="冷场判定" extra="安静多久后才考虑主动暖场（分钟）">
                  <InputNumber min={1} max={10080} />
                </Form.Item>}
                <Form.Item name="cooldownMinutes" label="参与冷却" extra="主动开口后，再次加入新话题前至少等几分钟。续聊单独计轮。">
                  <InputNumber min={0} max={10080} />
                </Form.Item>
                <Form.Item name="dailyLimit" label="每日参与上限" extra="达到后当天停止自动参与">
                  <InputNumber min={0} max={1000} />
                </Form.Item>
              </div>
              </div>
              <div hidden={hide("probability")}>
                <div className="agent-config-grid agent-config-grid-3 section-row">
                  {qq && <Form.Item name="proactiveProbability" label="暖场基础概率" extra="同一次暖场机会不会每分钟重新抽样。无人接话时会减少尝试。">
                    <InputNumber min={0} max={1} step={0.05} />
                  </Form.Item>}
                  <Form.Item name="proactiveActiveProbability" label="插话评估概率上限" extra="每次停顿按群聊节奏、人设和心情调整概率。进入评估后，模型仍可选择沉默。">
                    <InputNumber min={0} max={1} step={0.02} />
                  </Form.Item>
                  <Form.Item name="proactiveActiveWindowMinutes" label="活跃话题窗口" extra="最多回看几分钟。只看最近一段对话，同一人短时间连发算一轮。">
                    <InputNumber min={1} max={1440} />
                  </Form.Item>
                </div>
              </div>
            </section>}

            <section className="agent-config-section liquid-glass agent-config-floating" hidden={hide("memory")}>
              <div className="agent-config-section-head">
                <div>
                  <div className="agent-config-section-kicker">MEMORY & MEDIA</div>
                  <h3>{qq ? "记忆与媒体" : "消息留存"}</h3>
                  <p>{qq ? "设置原始消息保留周期、跨群记忆范围和媒体缓存策略。" : "Telegram 记忆按接收账号与群聊隔离。"}</p>
                </div>
              </div>
              <div className="agent-config-grid agent-config-grid-2">
                <Form.Item name="rawRetentionDays" label="原始消息保留" extra="到期后按记忆治理策略清理（天）">
                  <InputNumber min={1} max={365} />
                </Form.Item>
                {qq && <Form.Item name="crossGroupVisibility" label="跨群记忆">
                  <Select
                    options={[
                      { value: "isolated", label: "群隔离" },
                      { value: "public_summary", label: "共享低风险公开摘要" },
                    ]}
                  />
                </Form.Item>}
              </div>
              {qq && <div className="agent-config-toggle-card">
                <div>
                  <div className="agent-config-toggle-title">媒体缓存</div>
                  <div className="agent-config-toggle-help">缓存图片理解结果，减少重复识图调用；关闭不会影响普通文字对话。</div>
                </div>
                <Form.Item name="mediaCacheEnabled" valuePropName="checked" noStyle>
                  <Switch />
                </Form.Item>
              </div>}
              {qq && !manager && !hide("memory") && <VisionStatusCard />}
            </section>

            <section className="agent-config-section liquid-glass agent-config-floating" hidden={hide("tools")}>
              <div className="agent-config-section-head">
                <div>
                  <div className="agent-config-section-kicker">TOOLS</div>
                  <h3>特权工具权限</h3>
                  <p>限制 Agent 可以调用的高副作用能力，以及每天的调用额度。读取、记忆写入和普通消息发送不占此额度。</p>
                </div>
                {qq && (phone ? <Select {...toolPreset} prefix="预设" /> : <Segmented {...toolPreset} size="small" />)}
              </div>
              <div className="agent-config-grid agent-config-grid-2">
                <Form.Item name="adminToolDailyLimit" label="每日特权工具上限" extra="群管理操作和群文件发送共用此额度">
                  <InputNumber min={1} max={1000} />
                </Form.Item>
                <Form.Item name="criticalToolDailyLimit" label="每日高风险工具上限" extra="踢人、管理员变更、全员禁言和破坏性群文件操作单独计数">
                  <InputNumber min={1} max={100} />
                </Form.Item>
                <Form.Item
                  name="toolAllowlist"
                  label={qq ? "允许的特权工具" : "特权工具与绑定群私聊授权"}
                  extra={!qq && "绑定群只允许本人私聊查自己的资料。查看关系或确认删除前，须先允许查询本人画像。仍需启用 Telegram 私聊记忆并授权绑定群。"}
                  rules={qq ? [] : [{
                    validator: async (_, tools: string[] = []) => {
                      if (!tools.includes("get_person_profile") && tools.some((tool) => tool === "get_my_relationship" || tool === "forget_about_me")) {
                        throw new Error("请先允许私聊查询本人画像，或移除依赖此项的授权");
                      }
                    },
                  }]}
                >
                  <Select
                    mode="multiple" maxTagCount={phone ? 3 : undefined}
                    placeholder="未选择时不允许调用特权工具"
                    options={[
                      { value: "mute_member", label: "禁言 / 解除禁言" },
                      { value: "unmute_member", label: "仅解除禁言" },
                      { value: "recall_message", label: "撤回群消息" },
                      { value: "recall_bot_message", label: "仅撤回机器人自己的消息" },
                      { value: "create_group_announcement", label: "发布群公告" },
                      { value: "set_essence_message", label: "设置精华消息" },
                      { value: "remove_essence_message", label: "移出精华消息" },
                      { value: "delete_group_notice", label: "删除群公告" },
                      { value: "set_group_card", label: "修改群名片" },
                      { value: "set_special_title", label: "设置专属头衔" },
                      { value: "set_group_name", label: "修改群名称" },
                      { value: "create_group_folder", label: "创建群文件夹" },
                      { value: "send_file", label: "发送群文件" },
                      { value: "kick_member", label: "高风险 · 踢出成员" },
                      { value: "set_whole_group_mute", label: "高风险 · 全员禁言" },
                      { value: "set_group_admin", label: "高风险 · 设置管理员" },
                      { value: "delete_group_file", label: "高风险 · 删除群文件" },
                      { value: "move_group_file", label: "高风险 · 移动群文件" },
                      { value: "rename_group_file", label: "高风险 · 重命名群文件" },
                      { value: "delete_group_folder", label: "高风险 · 删除群文件夹" },
                      ...(!qq ? [
                        { value: "get_person_profile", label: "绑定群 · 私聊查询本人画像" },
                        { value: "get_my_relationship", label: "绑定群 · 私聊查看本人与 Bot 的关系" },
                        { value: "forget_about_me", label: "绑定群 · 私聊确认删除本人画像" },
                      ] : []),
                    ].filter((option) => !limits || limits.privilegedTools.includes(option.value))}
                  />
                </Form.Item>
              </div>
            </section>
          </div>

          {!phone && <aside className="agent-config-aside">
            <div className="agent-config-note-card liquid-glass agent-config-floating">
              <div className="agent-config-note-title">配置说明</div>
              <p>总开关只控制运行状态，不会清空这里的参数、已有记忆或人设。</p>
              <p>因此你可以先关闭 Agent，再安全调整各项策略，最后重新开启。</p>
            </div>
            <div className="agent-config-note-card agent-config-note-soft liquid-glass agent-config-floating">
              <div className="agent-config-note-title">推荐顺序</div>
              <ol>
                <li>先选择需要的聊天参与能力</li>
                <li>需要时再调整主动参与频率</li>
                <li>确认记忆边界</li>
                <li>最后开放管理工具</li>
              </ol>
            </div>
          </aside>}
        </div>

        {!phone && <div className="agent-config-savebar agent-config-floating" data-dirty={dirty}>
          <div>
            <strong>{dirty ? "有未保存的修改" : "配置已同步"}</strong>
            <span>{dirty ? "保存后立即按新策略运行" : "修改任意选项后可统一保存"}</span>
          </div>
          {submit}
        </div>}
      </div>
    </Form>
  );
}
