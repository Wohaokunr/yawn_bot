export type SessionRole = "admin" | "guest" | "user";

export type Platform = "qq" | "telegram";
export type GameId = "werewolf" | "rpg";

export interface LoginOptions {
  user: boolean;
  guest: boolean;
  telegram: boolean;
  rememberDays: number;
}

export interface SessionCapabilities {
  adminConsole: boolean;
  adminWrite: boolean;
  realtimeAdminStream: boolean;
  guestGroupRead: boolean;
  /** QQ 个人账号的自助页面（我管理的群、我的私聊人设） */
  selfService?: boolean;
}

export interface AuthSessionData {
  authenticated: true;
  role: SessionRole;
  csrfToken: string;
  sessionKey: string;
  platforms?: Platform[];
  features?: Record<string, { group: string[]; private: string[] }>;
  games?: GameId[];
  expiresAt: number;
  capabilities: SessionCapabilities;
  /** 个人账号会话的 QQ 号 */
  userId?: string;
  /** 登录时勾了“自动登录”（长效 Cookie） */
  remember?: boolean;
  /** 自动登录保持的天数（WEBUI_REMEMBER_DAYS） */
  rememberDays?: number;
  /** 刚登录时才有：这次是否新地点、上一次登录（只有 QQ 个人账号） */
  login?: LoginInfo;
}

export interface LoginRecord {
  at: string | null;
  device: string;
  location: string;
  method: string;
  methodLabel: string;
  newLocation: boolean;
  remember: boolean;
}

export interface LoginInfo {
  newLocation: boolean;
  location: string;
  device: string;
  activeCount: number;
  previous: LoginRecord | null;
}

export const SESSION_CHANNEL = "yawnbot.auth.changed";

// 同一页收发共用一个频道对象，避免登录成功后收到自己的消息并丢失当前链接。
let channel: BroadcastChannel | undefined;

export function watchSessionChanges(onChange: () => void) {
  if (!window.BroadcastChannel) return;
  channel = new BroadcastChannel(SESSION_CHANNEL);
  channel.onmessage = onChange;
  return () => {
    channel?.close();
    channel = undefined;
  };
}

export function notifySessionChange() {
  channel?.postMessage(null);
}
