import { ArrowLeftOutlined } from "@ant-design/icons";
import { Drawer, Segmented, Select } from "antd";
import { useRef, useSyncExternalStore } from "react";
import "./agent-sheet.css";

const phoneQuery = "(max-width: 767px)";

function observePhone(update: () => void) {
  const media = window.matchMedia(phoneQuery);
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
}

export function useAgentPhone(): boolean {
  return useSyncExternalStore(observePhone, () => window.matchMedia(phoneQuery).matches);
}

/** 切换同一个任务的不同视图，长表单的值保存在父级。 */
export function AgentViews({ label, views, value, onChange }: {
  label: string; views: string[][]; value: string; onChange: (key: string) => void;
}): React.JSX.Element {
  const options = views.map(([key, text]) => ({ value: key, label: text }));
  // 等宽分段在窄屏上合计约能容下 14 个汉字，避免长名称被截断。
  const compact = views.length > 4 || views.some(([, name]) => name.length * views.length > 14);
  const ref = useRef<HTMLDivElement>(null);
  const change = (key: string) => {
    onChange(key);
    const body = ref.current?.closest(".ant-drawer-body");
    if (body) body.scrollTop = 0;
  };
  return <div className="agent-views" ref={ref}>
    {compact ? <Select aria-label={label} value={value} options={options} onChange={change} />
      : <Segmented block aria-label={label} value={value} options={options} onChange={change} />}
  </div>;
}

export function AgentSheet({ title, open, onClose, children, extra, footer, keep = false, className = "", width = 620 }: {
  title: React.ReactNode;
  open: boolean;
  onClose: () => void;
  children: React.ReactNode;
  extra?: React.ReactNode;
  footer?: React.ReactNode;
  keep?: boolean;
  className?: string;
  width?: number;
}): React.JSX.Element {
  const phone = useAgentPhone();
  return <Drawer rootClassName={`agent-sheet ${className}`} open={open} title={title} size={`min(${width}px, 100vw)`} push={!phone}
    focusable={{ focusTriggerAfterClose: !phone || !window.matchMedia("(pointer: coarse)").matches }}
    closeIcon={<ArrowLeftOutlined />} extra={extra} footer={footer} onClose={onClose} destroyOnHidden={!keep}>
    {children}
  </Drawer>;
}
