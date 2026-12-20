import { AppstoreOutlined, DownOutlined, LeftOutlined, RightOutlined, SearchOutlined, UnorderedListOutlined } from "@ant-design/icons";
import { Button, Dropdown, Input } from "antd";
import { useLayoutEffect, useRef, useState } from "react";
import { useAgentPhone } from "../agent-workspace/AgentSheet";
import { PersonaRange } from "./PersonaRange";
import type { PersonaPreset, PersonaTemplate } from "../types";

const portraits = [
  "natural", "gentle_listener", "calm_rational", "lively_sidekick", "quiet_observer",
  "tsundere_catgirl", "genki_girl", "sharp_tongue", "study_buddy",
];

type Template = Pick<PersonaTemplate, "id" | "name" | "summary"> & Partial<PersonaTemplate> & { presetId?: string };
type Entry = { key: string; name: string; description: string; preset?: string; note?: string; search?: string[] };
interface LibraryProps {
  library: Template[];
  presets: PersonaPreset[];
  selected: string;
  select: (key: string) => void;
  pinned?: Entry[];
  scrubbable?: boolean;
  current?: string | null;
  children?: React.ReactNode;
}

export function PersonaLibrary({ library, presets, selected, select, pinned = [], scrubbable = true, current, children }: LibraryProps): React.JSX.Element {
  const phone = useAgentPhone();
  const [filter, setFilter] = useState("");
  const [source, setSource] = useState("");
  const [list, setList] = useState(false);
  const rail = useRef<HTMLDivElement>(null);
  const needle = filter.trim().toLocaleLowerCase();
  const items: Entry[] = [
    ...pinned,
    ...library.map((item) => ({
      key: `library:${item.id}`, name: item.name, description: item.summary, preset: item.card?.presetId ?? item.presetId,
      note: item.id === current ? "正在用" : item.isGlobal ? "全局人设" : item.isPrivateDefault ? "私聊默认" : undefined,
      search: item.card && [item.card.identity, item.card.personality, item.card.speakingStyle],
    })),
    ...presets.map(({ id, label, description, card }) => ({
      key: `preset:${id}`, name: label, description, preset: id, search: [card.identity, card.personality, card.speakingStyle],
    })),
  ];
  const entries = items.filter((item) => item.key.startsWith(source)
    && [item.name, item.description, item.note, ...(item.search ?? [])].join(" ").toLocaleLowerCase().includes(needle));
  const catalog = list || (!!needle && entries.length <= 2);
  const index = entries.findIndex((item) => item.key === selected);

  // 只移动横向轨道，避免滚动整个工作台或把输入焦点从搜索框抢走。
  useLayoutEffect(() => {
    const strip = rail.current;
    if (!strip || catalog) return;
    const button = strip.children[index] as HTMLElement | undefined;
    if (!button) { strip.scrollLeft = 0; return; }
    const instant = button.matches(":focus-visible") || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const left = button.offsetLeft;
    const width = button.offsetHeight;
    if (left < strip.scrollLeft || left + width > strip.scrollLeft + strip.clientWidth) {
      strip.scrollTo?.({ left: left - (strip.clientWidth - width) / 2, behavior: instant ? "instant" : "smooth" });
    }
  }, [index, catalog, filter, source]);

  const move = (direction: number, focus = false) => {
    const next = index < 0 ? (direction > 0 ? 0 : entries.length - 1) : (index + direction + entries.length) % entries.length;
    if (!entries[next]) return;
    if (focus) (rail.current?.children[next] as HTMLElement)?.focus({ preventScroll: true });
    select(entries[next].key);
  };

  const sources = [{ key: "", label: "全部" }, { key: "library:", label: "已保存" }, { key: "preset:", label: "内置" }];
  const viewLabel = list ? "切换到画廊" : "切换到列表";
  return <nav className="persona-library" aria-label="人设库">
    <header className="persona-library-tools">
      {phone ? <Dropdown trigger={["click"]} menu={{
        items: [...sources, { type: "divider" }, { key: "view", label: viewLabel }],
        selectable: true, selectedKeys: [source],
        onClick: ({ key }) => key === "view" ? setList(!list) : setSource(key),
      }}>
        <button type="button" className="persona-source">{sources.find((item) => item.key === source)?.label}人设 <DownOutlined /></button>
      </Dropdown> : <>
        <h3>人设库</h3>
        <div className="persona-filter" role="group" aria-label="人设来源">
          {sources.map(({ key, label }) => <button type="button" key={key} aria-pressed={source === key} onClick={() => setSource(key)}>{label}</button>)}
        </div>
      </>}
      <Input allowClear prefix={<SearchOutlined />} className="persona-search" enterKeyHint="search" value={filter} onChange={(event) => setFilter(event.target.value)}
        placeholder="搜索名字或性格" aria-label="搜索人设" />
      {!phone && <Button type="text" aria-label={viewLabel} title={viewLabel}
        icon={list ? <AppstoreOutlined /> : <UnorderedListOutlined />} onClick={() => setList(!list)} />}
      {children}
    </header>
    <div className={catalog ? "persona-catalog" : "persona-rail"} ref={rail}
      style={{ "--count": entries.length } as React.CSSProperties}
      onKeyDown={(event) => {
        if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
        event.preventDefault();
        move(event.key === "ArrowRight" ? 1 : -1, true);
      }}>
      {entries.map(({ key, name, description, preset, note }, i) => {
        const tile = Math.max(0, portraits.indexOf(preset ?? ""));
        return <button type="button" key={key} className="persona-choice" title={name + " · " + description}
          data-kind={key.split(":")[0]} aria-label={[name, note].filter(Boolean).join(" ")} aria-pressed={key === selected} onClick={() => select(key)}>
          <i className="persona-art" style={{ backgroundPosition: `${(tile % 3) * 50}% ${Math.floor(tile / 3) * 50}%` }} />
          <span className="persona-number" aria-hidden="true">{String(i + 1).padStart(2, "0")}</span>
          <span className="persona-caption">{note && <em>{note}</em>}<strong>{name}</strong></span>
          {catalog && <span className="persona-excerpt">{description}</span>}
        </button>;
      })}
    </div>
    {!entries.length ? <p role="status" className="persona-empty">{needle ? "没找到匹配的人设" : "这里还没有人设"}
      <Button type="link" onClick={() => { setFilter(""); setSource(""); }}>查看全部</Button></p>
      : !catalog && <div className="persona-seek">
        <button type="button" aria-label="上一套人设" disabled={entries.length < 2} onClick={() => move(-1)}><LeftOutlined /></button>
        <span className="persona-position">{index >= 0 ? String(index + 1).padStart(2, "0") : "–"} / {String(entries.length).padStart(2, "0")}</span>
        <div className="persona-tuning">
          {scrubbable && entries.length > 1 && <PersonaRange max={entries.length - 1} label="浏览人设"
            text={entries[index]?.name ?? "尚未选择"} value={Math.max(0, index)} onChange={(next) => select(entries[next].key)} />}
          <i style={{ transform: `translateX(${index * 100}%)`, width: `${100 / entries.length}%`, opacity: index < 0 ? 0 : 1 }} />
        </div>
        <button type="button" aria-label="下一套人设" disabled={entries.length < 2} onClick={() => move(1)}><RightOutlined /></button>
      </div>}
  </nav>;
}

export function PrivatePersonaPicker({ options, current, disabled, onTemplate, onPreset }: {
  options: Pick<LibraryProps, "library" | "presets">;
  current: string | null;
  disabled: boolean;
  onTemplate: (id: string) => void;
  onPreset: (id: string) => void;
}): React.JSX.Element | null {
  const [key, setKey] = useState("");
  const selected = key || (current ? "library:" + current : "");
  const template = options.library.find((item) => selected === `library:${item.id}`);
  const preset = options.presets.find((item) => selected === `preset:${item.id}`);
  if (!options.library.length && !options.presets.length) return null;
  return <div className="persona-picker">
    <PersonaLibrary library={options.library} presets={options.presets} selected={selected} current={current} select={setKey} />
    <div className="persona-pick-preview" aria-live="polite">
      {template ? <>
        <div><strong>{template.name}</strong><p>{template.summary}</p><p>模板更新时，私聊会同步变化。</p></div>
        <Button type="primary" disabled={disabled || current === template.id} onClick={() => onTemplate(template.id)}>
          {current === template.id ? "正在跟随" : "跟随这套人设"}
        </Button>
      </> : preset ? <>
        <div><strong>{preset.label}</strong><p>{preset.description}</p>
          {preset.card.examples[0] && <blockquote>{preset.card.examples[0]}</blockquote>}</div>
        <Button type="primary" disabled={disabled} onClick={() => onPreset(preset.id)}>套用预设，保留名字</Button>
      </> : <p>点选人设预览，确认后再切换。</p>}
    </div>
  </div>;
}
