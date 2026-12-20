import { ApiOutlined, SearchOutlined, TeamOutlined, UserOutlined } from "@ant-design/icons";
import { Input, Modal, Spin } from "antd";
import type { InputRef } from "antd";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import type { NavEntry } from "./nav-config";
import { platformName, scopeLink } from "./workspace";

interface Hit {
  id: string;
  platform: string;
  name: string | null;
}
interface Directory { groups: Hit[]; users: Hit[] }
interface PaletteItem {
  id: string;
  to: string;
  title: string;
  hint: string;
  icon: React.ReactNode;
  section: string;
  platform?: string;
  shortcuts?: { label: string; to: string }[];
}

function matches(entry: NavEntry, query: string) {
  const haystack = `${entry.label} ${entry.group} ${entry.description} ${entry.keywords ?? ""} ${entry.key}`.toLowerCase();
  return query.split(/\s+/).every((part) => haystack.includes(part));
}

function groupItem({ id, name, platform }: Hit): PaletteItem {
  const agent = "/agent/" + id;
  return {
    id: "g" + id, title: name || "未命名群", platform, section: "群组", icon: <ApiOutlined />,
    to: agent, hint: `${id} · Agent 工作台`,
    shortcuts: [
      { label: "成员与权限", to: "/groups/" + id + "?group.tab=members" },
      { label: "提示词", to: agent + "?tab=prompts" },
      { label: platform === "qq" ? "调试台" : "执行记录", to: agent + "?tab=debug" },
      { label: "定时任务", to: "/schedules?schedules.group=" + id },
    ],
  };
}

function userItem({ id, name, platform }: Hit): PaletteItem {
  const profile = "/users?user=" + id;
  return {
    id: "u" + id, title: name || "未命名用户", platform, section: "用户", icon: <UserOutlined />,
    to: profile, hint: `${id} · 用户档案`,
    shortcuts: [
      { label: "私聊功能", to: profile + "&user.tab=private" },
      { label: "好感与签到", to: profile + "&user.tab=affinity" },
      ...(platform === "qq" ? [{ label: "私聊 Agent", to: profile + "&user.tab=agent" }] : []),
    ],
  };
}

export function CommandPalette({
  open, entries, searchDirectory, platforms = [], platform = "", onClose, onNavigate,
}: {
  open: boolean;
  entries: NavEntry[];
  searchDirectory: boolean;
  platforms?: string[];
  platform?: string;
  onClose: () => void;
  onNavigate: (to: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState(platform);
  const [active, setActive] = useState(0);
  const [action, setAction] = useState(0);
  const [result, setResult] = useState<{ key: string; data?: Directory } | null>(null);
  const inputRef = useRef<InputRef>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const search = query.trim();
  const key = open && searchDirectory && search
    ? "/directory/search?" + new URLSearchParams({ search, ...(scope && { platform: scope }) })
    : "";
  const loading = !!key && result?.key !== key;
  const directory = key && result?.key === key ? result.data : undefined;
  const failed = !!key && !loading && !directory;

  const highlight = (index: number, shortcut = 0) => {
    setActive(index);
    setAction(shortcut);
  };

  useEffect(() => {
    if (open) return;
    setQuery("");
    setScope(platform);
    setResult(null);
    highlight(0);
  }, [open, platform]);

  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const { data } = await api<Directory>(key, { signal: controller.signal });
        if (!controller.signal.aborted) setResult({ key, data });
      } catch {
        if (!controller.signal.aborted) setResult({ key });
      }
    }, 200);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [key]);

  const items = useMemo<PaletteItem[]>(() => {
    const pages = entries
      .filter((entry) => !search || matches(entry, search.toLowerCase()))
      .map((entry) => ({
        id: "page-" + entry.key, to: entry.key, title: entry.label,
        hint: entry.description, icon: entry.icon, section: "页面",
      }));
    return directory
      ? [...pages, ...directory.groups.map(groupItem), ...directory.users.map(userItem)]
      : pages;
  }, [entries, directory, search]);

  const current = items[active];
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)?.scrollIntoView?.({ block: "nearest" });
  }, [active]);

  const choose = (item: PaletteItem, target: string) => {
    onClose();
    onNavigate(scopeLink(target, item.platform ?? scope));
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || !items.length) return;
    const { key, currentTarget } = event;
    const count = current?.shortcuts?.length ?? 0;
    if (key === "ArrowUp" || key === "ArrowDown") {
      event.preventDefault();
      highlight((active + (key === "ArrowDown" ? 1 : -1) + items.length) % items.length);
    } else if (key === "Enter" && current) {
      event.preventDefault();
      choose(current, current.shortcuts?.[action - 1]?.to ?? current.to);
    } else if (count && !event.shiftKey && !event.ctrlKey && !event.metaKey &&
      currentTarget.selectionStart === query.length && (key === "ArrowRight" || (key === "ArrowLeft" && action))) {
      event.preventDefault();
      setAction((action + (key === "ArrowRight" ? 1 : -1) + count + 1) % (count + 1));
    }
  };

  return (
    <Modal open={open} onCancel={onClose} footer={null} closable={false} width={620}
      className="command-palette" afterOpenChange={(visible) => { if (visible) inputRef.current?.focus(); }} destroyOnHidden>
      <Input
        ref={inputRef} size="large" variant="borderless" maxLength={120}
        prefix={<SearchOutlined />} suffix={loading ? <Spin size="small" /> : <kbd className="palette-kbd">Esc</kbd>}
        placeholder={searchDirectory ? "输入页面、群名、昵称或完整平台 ID" : "跳转到页面"}
        aria-label={searchDirectory ? "搜索页面、群组或用户" : "搜索页面"}
        role="combobox" aria-expanded={open} aria-controls="palette-results" aria-autocomplete="list"
        aria-activedescendant={current ? `jump-${active}-${action}` : undefined}
        value={query} onChange={(event) => { setQuery(event.target.value); highlight(0); }} onKeyDown={onKeyDown}
      />
      {searchDirectory && platforms.length > 1 && <div className="palette-scopes" aria-label="目录平台">
        {["", ...platforms].map((source) => <button key={source} type="button" aria-pressed={scope === source}
          onClick={() => { setScope(source); highlight(0); inputRef.current?.focus(); }}>
          {source ? platformName(source) : "全部平台"}
        </button>)}
      </div>}
      <div id="palette-results" className="palette-list" ref={listRef} role="listbox" aria-label="搜索结果" aria-busy={loading}>
        {items.map((item, index) => {
          const selected = active === index;
          return <div key={item.id}>
            {item.section !== items[index - 1]?.section && <div className="palette-section">{item.section}</div>}
            <div data-index={index} className={`palette-item${selected ? " is-active" : ""}`}>
              <button type="button" role="option" id={`jump-${index}-0`} aria-selected={selected && !action}
                className="palette-main" onMouseMove={() => highlight(index)} onClick={() => choose(item, item.to)}>
                <span className="palette-item-icon">{item.icon}</span>
                <span className="palette-item-text">
                  <span className="palette-item-title">{item.title}</span>
                  <span className="palette-item-hint">
                    {item.platform && <b data-platform={item.platform}>{platformName(item.platform)} · </b>}{item.hint}
                  </span>
                </span>
                {selected && !action && <kbd className="palette-kbd">↵</kbd>}
              </button>
              {item.shortcuts && <div className="palette-shortcuts">
                {item.shortcuts.map((link, i) => <button key={link.to} type="button" role="option"
                  id={`jump-${index}-${i + 1}`} aria-selected={selected && action === i + 1}
                  aria-label={item.title + " · " + link.label} onMouseMove={() => highlight(index, i + 1)}
                  onClick={() => choose(item, link.to)}>{link.label}</button>)}
              </div>}
            </div>
          </div>;
        })}
        {(failed || (!items.length && !loading)) && <div className="palette-empty">
          <TeamOutlined />
          <span>{failed ? "暂时无法查询目录" : searchDirectory ? "没有匹配的页面、群组或用户" : "没有匹配的页面"}</span>
        </div>}
      </div>
      <div className="palette-footer">
        <span><kbd className="palette-kbd">↑</kbd><kbd className="palette-kbd">↓</kbd> 选择</span>
        {current?.shortcuts && <span><kbd className="palette-kbd">←</kbd><kbd className="palette-kbd">→</kbd> 切换操作</span>}
        <span className="palette-footer-hint"><kbd className="palette-kbd">↵</kbd> 打开</span>
      </div>
    </Modal>
  );
}
