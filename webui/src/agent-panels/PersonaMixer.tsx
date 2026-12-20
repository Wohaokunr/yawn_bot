import { UndoOutlined } from "@ant-design/icons";
import { useRef } from "react";
import { PERSONA_SOCIAL_TRAITS, PERSONA_TRAIT_META, PERSONA_VOICE_TRAITS, type PersonaTraitKey } from "../agent-meta";
import { PersonaRange } from "./PersonaRange";
import type { PersonaCard } from "../types";

export const traits = [...PERSONA_VOICE_TRAITS, ...PERSONA_SOCIAL_TRAITS];
const axes = traits.map((key, index) => {
  const angle = index * Math.PI / 3;
  return { key, x: Math.sin(angle), y: -Math.cos(angle), ...PERSONA_TRAIT_META[key] };
});
const step = 16;
function outline(level: number | PersonaCard) {
  return "M" + axes.map(({ key, x, y }) => {
    const r = step * (1 + (typeof level === "number" ? level : level[key]));
    return `${x * r},${y * r}`;
  }).join(" L") + " Z";
}

export function PersonaMixer({ value, onChange, baseline, original, canEdit = () => true }: {
  value: PersonaCard;
  onChange: (value: PersonaCard) => void;
  baseline?: PersonaCard;
  original?: PersonaCard;
  canEdit?: (field: PersonaTraitKey) => boolean;
}): React.JSX.Element {
  const drag = useRef<typeof axes[number] | null>(null);
  const changed = original && traits.some((key) => original[key] !== value[key]);
  const compare = baseline && traits.some((key) => baseline[key] !== value[key]);
  const set = (key: PersonaTraitKey, level: number) => {
    if (value[key] !== level && canEdit(key)) onChange({ ...value, [key]: level });
  };
  const adjust = (event: React.PointerEvent<SVGSVGElement>) => {
    const svg = event.currentTarget;
    const matrix = svg.getScreenCTM();
    if (!matrix || !event.isPrimary) return;
    const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    // 按下时锁定最近的一轴。拖过中心仍调整同一项，不会误改对面的性格。
    const project = (axis: typeof axes[number]) => x * axis.x + y * axis.y;
    if (event.type === "pointerdown" && event.button === 0) {
      if (event.pointerType === "touch" && !(event.target instanceof SVGCircleElement)) return;
      if (Math.hypot(x, y) < 8) return;
      const axis = axes.reduce((a, b) => project(a) > project(b) ? a : b);
      if (!canEdit(axis.key)) return;
      drag.current = axis;
      svg.setPointerCapture(event.pointerId);
    }
    if (drag.current) set(drag.current.key, Math.min(4, Math.max(0, Math.round(project(drag.current) / step) - 1)));
  };
  return <section className="persona-mixer" aria-label="表达和互动">
    <header>
      <strong>性格调节</strong>
      {compare && <span className="persona-reference">本群当前</span>}
      {original && <button type="button" disabled={!changed} onClick={() => {
        const next = { ...value };
        for (const key of traits) if (canEdit(key)) next[key] = original[key];
        onChange(next);
      }}><UndoOutlined /> 还原档位</button>}
    </header>
    <div className="persona-mix-body">
      <svg className="persona-radar" viewBox="-126 -108 252 216" aria-hidden="true"
        onPointerDown={adjust} onPointerMove={adjust} onLostPointerCapture={() => { drag.current = null; }}>
        <g className="persona-grid">
          {[0, 1, 2, 3, 4].map((i) => <path key={i} d={outline(i)} />)}
          {axes.map(({ key, x, y }) => <line key={key} x2={x * 80} y2={y * 80} />)}
        </g>
        {compare && <path className="persona-ghost" d={outline(baseline)} />}
        <path className="persona-shape" d={outline(value)} />
        {axes.map(({ key, label, x, y }) => {
          const radius = (value[key] + 1) * step;
          return <g key={key}>
            <g className="persona-point" style={{ transform: `translate(${x * radius}px,${y * radius}px)` }}>
              <circle r="4" />
              <circle r="11" fill="transparent" stroke="none" />
            </g>
            <text textAnchor={Math.abs(x) < .1 ? "middle" : x > 0 ? "start" : "end"} x={x * 91} y={y * 96 + 5}>{label}</text>
          </g>;
        })}
      </svg>
      <div className="persona-faders"><div className="persona-traits">
        {axes.map(({ key, label, levels, help }) => <label key={key} title={help}>
          <span>{label}</span>
          <span className="persona-fader" style={{ "--level": value[key] / 4 } as React.CSSProperties}>
            <span className="persona-track"><i /><b /></span>
            <PersonaRange label={label} text={levels[value[key]]} max={4} disabled={!canEdit(key)}
              value={value[key]} onChange={(next) => set(key, next)} />
          </span>
          <span>{levels[value[key]]}</span>
        </label>)}
      </div></div>
    </div>
  </section>;
}
