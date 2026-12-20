import { createContext, useContext } from "react";
import type { AuthSessionData, Platform } from "./auth-session";

export const Workspace = createContext<Pick<AuthSessionData, "platforms" | "games" | "features" | "userId">>({});
export const useWorkspace = () => useContext(Workspace);

export const platformName = (platform: string) =>
  platform === "qq" ? "QQ" : platform === "telegram" ? "Telegram" : platform;

export function platformScope(platforms?: Platform[], requested?: string | null): Platform | "" {
  if (platforms?.length === 1) return platforms[0];
  return requested === "qq" || requested === "telegram" ? requested : "";
}

export function platformField(path: string) {
  if (path === "/groups" || path.startsWith("/groups/") || path.startsWith("/agent/")) return "groups.platform";
  if (path === "/users") return "users.platform";
  return ["/overview", "/platform-status", "/audits", "/guest-access", "/affinity", "/fanqie", "/schedules"].includes(path) ? "platform" : null;
}

export function scopeLink(path: string, scope: string) {
  if (!scope) return path;
  const [base, query] = path.split("?");
  const field = platformField(base);
  if (!field) return path;
  const params = new URLSearchParams(query);
  if (!params.has(field)) params.set(field, scope);
  return base + "?" + params;
}
