import { useRef } from "react";

// 原生 range 会在按下时先跳档，随后才判定为页面滚动。触摸只接受点按或明确的横拖。
export function PersonaRange({ max, value, disabled, label, text, onChange }: {
  max: number;
  value: number;
  disabled?: boolean;
  label: string;
  text: string;
  onChange: (next: number) => void;
}): React.JSX.Element {
  const start = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  const scrub = (event: React.PointerEvent<HTMLInputElement>) => {
    const origin = start.current;
    if (!origin || disabled) return;
    const dx = Math.abs(event.clientX - origin.x);
    const dy = Math.abs(event.clientY - origin.y);
    if (!origin.moved) {
      if (dy > 6 && dy > dx) { start.current = null; return; }
      if (dx < 6 && event.type === "pointermove") return;
      origin.moved = true;
    }
    const { left, width } = event.currentTarget.getBoundingClientRect();
    const next = Math.max(0, Math.min(max, Math.round((event.clientX - left - 8) * max / (width - 16))));
    if (next !== value) onChange(next);
  };
  return <input type="range" aria-label={label} aria-valuetext={text} min={0} max={max} step={1}
    disabled={disabled} value={value}
    onPointerDown={(event) => {
      if (event.pointerType !== "touch" || !event.isPrimary) return;
      event.preventDefault();
      start.current = { x: event.clientX, y: event.clientY, moved: false };
    }}
    onPointerMove={scrub}
    onPointerUp={(event) => { scrub(event); start.current = null; }}
    onPointerCancel={() => { start.current = null; }}
    onChange={(event) => { if (!start.current) onChange(event.target.valueAsNumber); }}
  />;
}
