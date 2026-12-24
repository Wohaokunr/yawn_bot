import type { EnvironmentEntry } from "./types";

export const MODEL_CONFIGS = [
  {
    title: "默认模型",
    description: "复杂对话、KP 与狼人杀决策",
    modelKey: "AI_MODEL",
    providerKey: "AI_DEFAULT_PROVIDER",
    apiKey: "AI_DEFAULT_API",
    thinkingKey: "AI_DEFAULT_THINKING",
    effortKey: "AI_DEFAULT_REASONING_EFFORT",
    multimodalKey: "AI_DEFAULT_MULTIMODAL",
  },
  {
    title: "轻量模型",
    description: "高频短文本与结构化任务；留空回退默认模型",
    modelKey: "AI_LIGHT_MODEL",
    providerKey: "AI_LIGHT_PROVIDER",
    apiKey: "AI_LIGHT_API",
    thinkingKey: "AI_LIGHT_THINKING",
    effortKey: "AI_LIGHT_REASONING_EFFORT",
    multimodalKey: "AI_LIGHT_MULTIMODAL",
  },
  {
    title: "识图模型",
    description: "图片描述与不支持图片时的转述降级",
    modelKey: "AI_VISION_MODEL",
    providerKey: "AI_VISION_PROVIDER",
    apiKey: "AI_VISION_API",
    thinkingKey: "AI_VISION_THINKING",
    effortKey: "AI_VISION_REASONING_EFFORT",
    multimodalKey: undefined,
  },
  {
    title: "决策模型",
    description: "Decisions API · 独立判断工具需求和参与时机，正文沿用生成模型",
    modelKey: "AI_DECISION_MODEL",
    providerKey: "AI_DECISION_PROVIDER",
    apiKey: undefined,
    thinkingKey: undefined,
    effortKey: undefined,
    multimodalKey: undefined,
  },
] as const;

export const TASK_CONFIGS = [
  {
    plugin: "Agent",
    tasks: [
      ["普通对话 / 工具", "AGENT_DIALOGUE_LLM_PROFILE", "AGENT_DIALOGUE_THINKING"],
      ["主动发言", "AGENT_PROACTIVE_LLM_PROFILE", "AGENT_PROACTIVE_THINKING"],
      ["记忆整理", "AGENT_MEMORY_LLM_PROFILE", "AGENT_MEMORY_THINKING"],
      ["图片描述", "AGENT_IMAGE_LLM_PROFILE", "AGENT_IMAGE_THINKING"],
      ["工具路由", "AGENT_ROUTER_LLM_PROFILE", "AGENT_ROUTER_THINKING"],
    ],
  },
  {
    plugin: "RPG",
    tasks: [
      ["KP 叙事 / 工具", "RPG_KP_LLM_PROFILE", "RPG_KP_THINKING"],
      ["NPC 路由", "RPG_NPC_ROUTER_LLM_PROFILE", "RPG_NPC_ROUTER_THINKING"],
      ["NPC 短对白", "RPG_NPC_LLM_PROFILE", "RPG_NPC_THINKING"],
    ],
  },
  {
    plugin: "狼人杀",
    tasks: [
      ["AI 行动决策", "WW_DECISION_LLM_PROFILE", "WW_DECISION_THINKING"],
      ["AI 短发言", "WW_SPEECH_LLM_PROFILE", "WW_SPEECH_THINKING"],
    ],
  },
] as const;

export const MODEL_PANEL_KEYS = MODEL_CONFIGS.flatMap((item) => [
  item.modelKey,
  item.providerKey,
  ...(item.apiKey ? [item.apiKey, item.thinkingKey, item.effortKey] : ["AGENT_ROUTER_DECISIONS", "AGENT_PROACTIVE_DECISIONS"]),
  ...(item.multimodalKey ? [item.multimodalKey] : []),
]);

export const TASK_PANEL_KEYS = TASK_CONFIGS.flatMap((group) =>
  group.tasks.flatMap(([, profileKey, thinkingKey]) => [profileKey, thinkingKey]),
);

export const LLM_CONFIG_KEYS = new Set<string>([
  ...MODEL_PANEL_KEYS,
  ...TASK_PANEL_KEYS,
  "AI_BASE_URL",
  "AI_API_KEY",
  "AI_PROVIDERS",
  "AI_PROXY_PROVIDERS",
  "AI_PROVIDER_API_KEYS",
]);

const ENUM_LABELS: Record<string, string> = {
  chat: "Chat Completions",
  responses: "Responses API",
  default: "默认模型",
  light: "轻量模型",
  vision: "识图模型",
  inherit: "继承模型档位",
  auto: "自动",
  enabled: "开启推理",
  none: "不推理",
  minimal: "最少推理",
  low: "低推理等级",
  medium: "中推理等级",
  high: "高推理等级",
  xhigh: "超高推理等级",
  max: "最高推理等级",
  disabled: "关闭推理",
  supported: "支持图片",
  unsupported: "不支持图片",
};

export function enumLabel(item: EnvironmentEntry, value: string): string {
  if (value === "auto") {
    return item.key.endsWith("_MULTIMODAL")
      ? "auto（自动探测图片能力）"
      : "auto（不发送推理参数）";
  }
  const label = ENUM_LABELS[value];
  return label ? `${value}（${label}）` : value;
}

export function filterEnvironmentEntries(
  entries: EnvironmentEntry[],
  search: string,
): EnvironmentEntry[] {
  const needle = search.trim().toLocaleLowerCase();
  if (!needle) return entries;
  return entries.filter((item) =>
    [item.key, item.section, item.description].some((value) =>
      value.toLocaleLowerCase().includes(needle),
    ),
  );
}

export function groupEnvironmentEntries(
  entries: EnvironmentEntry[],
): Array<{ section: string; entries: EnvironmentEntry[] }> {
  const groups = new Map<string, EnvironmentEntry[]>();
  for (const item of entries) {
    const group = groups.get(item.section) ?? [];
    group.push(item);
    groups.set(item.section, group);
  }
  return [...groups].map(([section, grouped]) => ({ section, entries: grouped }));
}
