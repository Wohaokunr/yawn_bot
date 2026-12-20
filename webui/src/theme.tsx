/* ── 主题（浅色 / 深色）唯一入口 ─────────────────────────────
   - 用户偏好：system（跟随系统）/ light / dark，存 localStorage `yawnbot.theme`；
   - 实际生效的主题写到 <html data-theme="light|dark">，CSS 变量据此切换
     （浅色取值在 theme-anime.css 的 :root，深色覆盖在 theme-dark.css）；
   - antd 的 ConfigProvider 也在这里，深色时换 darkAlgorithm 和对应 token。
   新页面只要颜色都走 CSS 变量或 antd token，就自动支持深色；
   TSX 里需要按主题分支时用 useThemeMode().resolved。 */
import { MoonOutlined, SunOutlined, DesktopOutlined } from "@ant-design/icons";
import { Button, ConfigProvider, Dropdown, Tooltip, theme } from "antd";
import type { MenuProps, ThemeConfig } from "antd";
import zhCN from "antd/locale/zh_CN";
import { flushSync } from "react-dom";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export type ThemeMode = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

export const THEME_STORAGE_KEY = "yawnbot.theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

// 中英文都用系统 UI 字体：PingFang / HarmonyOS / 微软雅黑与 SF / Segoe 字重和字宽一致，
// 不再混一套圆体拉丁字体，数字和表格更整齐。
const FONT_FAMILY =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Hiragino Sans GB", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif';

/** 两套主题共用的 token（形状、字体、按钮手感）。 */
const SHARED_TOKEN = {
  borderRadius: 8,
  borderRadiusLG: 12,
  fontFamily: FONT_FAMILY,
  fontSize: 14,
  controlHeight: 36,
};

const SHARED_COMPONENTS = {
  Card: { borderRadius: 12, borderRadiusLG: 12, headerFontSize: 15, headerHeight: 52, bodyPadding: 20 },
  Button: { borderRadius: 8, borderRadiusLG: 10, controlHeight: 36, controlHeightLG: 42, fontWeight: 580, primaryShadow: "none", defaultShadow: "none", dangerShadow: "none" },
  Menu: { itemBg: "transparent", itemBorderRadius: 8, activeBarBorderWidth: 0, itemMarginInline: 10, itemHeight: 38, groupTitleFontSize: 12 },
  Table: { headerSplitColor: "transparent", cellPaddingBlock: 12 },
  Tabs: { horizontalItemGutter: 24, titleFontSize: 14 },
};

/** 颜色与 theme-anime.css :root 保持一致。 */
export const LIGHT_THEME: ThemeConfig = {
  algorithm: theme.defaultAlgorithm,
  token: {
    ...SHARED_TOKEN,
    colorPrimary: "#d53d1e",
    colorInfo: "#3b82f6",
    colorSuccess: "#00846f",
    colorWarning: "#d97706",
    colorError: "#dc2626",
    colorTextBase: "#101e32",
    colorLink: "#be3015",
    colorLinkHover: "#d53d1e",
    colorBgLayout: "transparent",
    colorTextSecondary: "#4c6076",
    colorTextTertiary: "#68798e",
    colorTextPlaceholder: "#697b8d",
    colorBorder: "#dce2e9",
    colorBorderSecondary: "#e8edf2",
  },
  components: {
    Layout: { siderBg: "#ffffff", headerBg: "rgba(255, 255, 255, 0.88)", bodyBg: "transparent" },
    Menu: {
      ...SHARED_COMPONENTS.Menu,
      itemColor: "#4c6076",
      itemHoverBg: "#f1f4f7",
      itemHoverColor: "#101e32",
      itemSelectedBg: "#fff2eb",
      itemSelectedColor: "#b83118",
    },
    Card: { ...SHARED_COMPONENTS.Card, colorBorderSecondary: "#e8edf2", boxShadowTertiary: "0 1px 2px rgba(24, 20, 34, 0.04)" },
    Table: { ...SHARED_COMPONENTS.Table, headerBg: "#f5f7fa", headerColor: "#4c6076", rowHoverBg: "#f5f7fa", borderColor: "#e8edf2" },
    Tabs: { inkBarColor: "#d53d1e", itemSelectedColor: "#b83118", itemHoverColor: "#d53d1e" },
    // colorBgLayout 设成了透明（页面底色由 CSS 给），Segmented 的轨道默认取它，会变成“看不见的分段”，这里显式给底色
    Segmented: { trackBg: "#e8edf2", itemSelectedBg: "#ffffff", itemColor: "#4c6076", itemHoverColor: "#101e32", itemHoverBg: "rgba(0, 0, 0, 0.04)" },
    Button: SHARED_COMPONENTS.Button,
  },
};

/** 颜色与 theme-dark.css 保持一致。 */
export const DARK_THEME: ThemeConfig = {
  algorithm: theme.darkAlgorithm,
  token: {
    ...SHARED_TOKEN,
    colorPrimary: "#ff7753",
    colorPrimaryText: "#ffa88c",
    colorTextLightSolid: "#0b1728",
    colorInfo: "#60a5fa",
    colorSuccess: "#52d7b4",
    colorWarning: "#f0a13a",
    colorError: "#f06a6a",
    colorTextBase: "#edf5ff",
    colorTextPlaceholder: "#94aac3",
    colorTextDisabled: "#8191a7",
    colorLink: "#ff9279",
    colorLinkHover: "#ffa88c",
    colorBgBase: "#091323",
    colorBgContainer: "#101f33",
    colorBgElevated: "#1a2c43",
    colorBgLayout: "transparent",
    colorBorder: "#2b4057",
    colorBorderSecondary: "#203248",
  },
  components: {
    Layout: { siderBg: "#101f33", headerBg: "rgba(9, 19, 35, 0.86)", bodyBg: "transparent" },
    Menu: {
      ...SHARED_COMPONENTS.Menu,
      itemColor: "#b3c4d9",
      itemHoverBg: "#14263c",
      itemHoverColor: "#edf5ff",
      itemSelectedBg: "#462821",
      itemSelectedColor: "#ffa88c",
      darkItemBg: "transparent",
    },
    Card: { ...SHARED_COMPONENTS.Card, colorBorderSecondary: "#203248", boxShadowTertiary: "0 1px 2px rgba(0, 0, 0, 0.3)" },
    Table: { ...SHARED_COMPONENTS.Table, headerBg: "#14263c", headerColor: "#b3c4d9", rowHoverBg: "#162c44", borderColor: "#203248" },
    Tabs: { inkBarColor: "#ff7753", itemSelectedColor: "#ffa88c", itemHoverColor: "#ff9279" },
    Segmented: { trackBg: "#1a2c43", itemSelectedBg: "#30465f", itemColor: "#b3c4d9", itemHoverColor: "#edf5ff", itemHoverBg: "rgba(255, 255, 255, 0.06)" },
    Button: SHARED_COMPONENTS.Button,
  },
};

export function readThemeMode(): ThemeMode {
  try {
    const value = window.localStorage.getItem(THEME_STORAGE_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

function writeThemeMode(mode: ThemeMode): void {
  try {
    if (mode === "system") window.localStorage.removeItem(THEME_STORAGE_KEY);
    else window.localStorage.setItem(THEME_STORAGE_KEY, mode);
  } catch {
    // 隐私模式下无法持久化，只在本次会话生效
  }
}

function systemPrefersDark(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(DARK_QUERY).matches;
}

export function resolveTheme(mode: ThemeMode, prefersDark: boolean): ResolvedTheme {
  if (mode === "system") return prefersDark ? "dark" : "light";
  return mode;
}

/** 把生效主题写到 <html>，index.html 里的内联脚本在首帧前做同样的事以免闪白。 */
export function applyThemeToDocument(resolved: ResolvedTheme): void {
  const root = document.documentElement;
  root.dataset.theme = resolved;
  root.style.colorScheme = resolved;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", resolved === "dark" ? "#091323" : "#f1f4f7");
}

interface ThemeContextValue {
  mode: ThemeMode;
  resolved: ResolvedTheme;
  setMode: (mode: ThemeMode) => void;
}

const ThemeContext = createContext<ThemeContextValue>({ mode: "system", resolved: "light", setMode: () => undefined });

export function useThemeMode(): ThemeContextValue {
  return useContext(ThemeContext);
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [mode, setModeState] = useState<ThemeMode>(readThemeMode);
  const [prefersDark, setPrefersDark] = useState<boolean>(systemPrefersDark);
  const resolved = resolveTheme(mode, prefersDark);

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(DARK_QUERY);
    const onChange = (event: MediaQueryListEvent) => setPrefersDark(event.matches);
    query.addEventListener?.("change", onChange);
    return () => query.removeEventListener?.("change", onChange);
  }, []);

  // 其他标签页切换主题时同步
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === THEME_STORAGE_KEY) setModeState(readThemeMode());
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  useEffect(() => {
    applyThemeToDocument(resolved);
  }, [resolved]);

  const setMode = useCallback((next: ThemeMode) => {
    writeThemeMode(next);
    if (document.startViewTransition && resolveTheme(next, prefersDark) !== resolved
      && window.matchMedia("(prefers-reduced-motion: no-preference)").matches) {
      document.startViewTransition(() => flushSync(() => setModeState(next)));
    } else {
      setModeState(next);
    }
  }, [prefersDark, resolved]);

  const value = useMemo(() => ({ mode, resolved, setMode }), [mode, resolved, setMode]);

  return (
    <ThemeContext.Provider value={value}>
      {/* button.autoInsertSpace=false：antd 默认会把两个汉字的按钮写成“刷 新”“保 存” */}
      <ConfigProvider locale={zhCN} theme={resolved === "dark" ? DARK_THEME : LIGHT_THEME} button={{ autoInsertSpace: false }}>
        {children}
      </ConfigProvider>
    </ThemeContext.Provider>
  );
}

const MODE_LABELS: Record<ThemeMode, string> = { system: "跟随系统", light: "浅色", dark: "深色" };

/** 顶栏 / 登录页用的主题切换按钮：点开选 跟随系统 / 浅色 / 深色。 */
export function ThemeToggle({ className }: { className?: string }) {
  const { mode, resolved, setMode } = useThemeMode();
  const [menuOpen, setMenuOpen] = useState(false);
  const items: MenuProps["items"] = [
    { key: "system", icon: <DesktopOutlined />, label: MODE_LABELS.system },
    { key: "light", icon: <SunOutlined />, label: MODE_LABELS.light },
    { key: "dark", icon: <MoonOutlined />, label: MODE_LABELS.dark },
  ];
  const label = `外观：${MODE_LABELS[mode]}${mode === "system" ? `（当前${MODE_LABELS[resolved]}）` : ""}`;
  return (
    <Dropdown
      trigger={["click"]}
      open={menuOpen}
      onOpenChange={setMenuOpen}
      menu={{ items, selectable: true, selectedKeys: [mode], onClick: ({ key }) => { setMode(key as ThemeMode); setMenuOpen(false); } }}
    >
      <Tooltip title={label} open={menuOpen ? false : undefined}>
        <Button
          className={["theme-toggle", className].filter(Boolean).join(" ")}
          type="text"
          aria-label={label}
          icon={resolved === "dark" ? <MoonOutlined /> : <SunOutlined />}
        />
      </Tooltip>
    </Dropdown>
  );
}
