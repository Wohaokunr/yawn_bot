// 与服务端按北京时间划分的日期和整点一致。未标时区的业务字段已经是北京时间。
const clock = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", hour12: false,
  year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit",
});

export function formatTime(value?: string | number | null): string {
  if (value == null || value === "") return "—";
  if (typeof value === "string" && !/(?:Z|[+-]\d\d:\d\d)$/.test(value)) {
    return value.replace("T", " ").slice(0, 19);
  }
  const instant = typeof value === "number" ? value : Date.parse(value);
  return Number.isFinite(instant) ? clock.format(instant).replaceAll("/", "-") : "—";
}

export function formatEpoch(seconds?: number | null): string {
  return seconds && seconds > 0 ? formatTime(seconds * 1000) : "—";
}

export function relativeTime(value: string | null | undefined, now: number = Date.now()): string {
  if (!value) return "—";
  const seconds = Math.round((now - new Date(value).getTime()) / 1000);
  if (!Number.isFinite(seconds)) return "—";
  if (seconds < 45) return "刚刚";
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))} 分钟前`;
  if (seconds < 86_400) return `${Math.round(seconds / 3600)} 小时前`;
  return `${Math.round(seconds / 86_400)} 天前`;
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)}s`;
}
