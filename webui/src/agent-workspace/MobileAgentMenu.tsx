import { DownOutlined } from "@ant-design/icons";
import { Drawer } from "antd";
import { useState } from "react";
import { createPortal } from "react-dom";

export function MobileAgentMenu({ target, title, current, children }: {
  target: HTMLElement;
  title: string;
  current: string;
  children: (close: () => void) => React.ReactNode;
}): React.JSX.Element {
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  return <>
    {createPortal(
      <button type="button" aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen(true)}>
        <span>{title}</span>
        <strong>{current}</strong>
        <DownOutlined />
      </button>, target,
    )}
    <Drawer placement="bottom" size="auto" rootClassName="agent-menu" title={title}
      open={open} onClose={close} destroyOnHidden>
      {children(close)}
    </Drawer>
  </>;
}
