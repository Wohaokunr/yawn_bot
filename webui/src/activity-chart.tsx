import { useState } from "react";
import { ArrowRightOutlined } from "@ant-design/icons";
import type { AgentActivity, OverviewStats } from "./types";
import "./activity-chart.css";

type Hour = AgentActivity["buckets"][number];
export const hourLabel = (hour: string) => hour.slice(5, 16).replace("T", " ");
type Series = "members" | "bot";
const series: Series[] = ["members", "bot"];

/** 数据库按北京时间整点分桶。跨日或浏览器处于其他时区时仍按原时区对齐。 */
export function hourlyActivity(activity: OverviewStats["activity"], platforms: string[]): Hour[] {
  const start = Date.parse(activity.seriesStart.slice(0, 19) + "Z");
  const rows = activity.hourly.filter((row) => platforms.includes(row.platform));
  return Array.from({ length: 24 }, (_, i) => {
    const time = new Date(start + i * 3600_000).toISOString().slice(0, 13).replace("T", " ");
    const hour = { hour: time.replace(" ", "T") + ":00:00+08:00", members: 0, bot: 0 };
    for (const row of rows) {
      if (row.hour !== time) continue;
      hour.members += row.members;
      hour.bot += row.bot;
    }
    return hour;
  });
}

type Props = {
  data: Hour[];
  openHour: (hour: string) => void;
  group?: boolean;
};

export function ActivityChart({ data, openHour, group }: Props) {
  const [cursor, setCursor] = useState<number>();
  const last = data.length - 1;
  const x = (i: number) => i * 690 / last;
  const position = (i: number) => (i / last * 100) + "%";
  const [only, setOnly] = useState<Series | null>(null);
  const visible = only ? [only] : series;
  const peak = Math.max(1, ...data.flatMap((hour) => visible.map((name) => hour[name])));
  const step = 10 ** Math.max(0, Math.floor(Math.log10(peak)) - 1);
  const top = Math.ceil(peak / (step * 4)) * step * 4;
  const y = (n: number) => 144 * (1 - n / top);
  const index = Math.min(cursor ?? last, last);
  const ticks = Array.from({ length: 5 }, (_, i) => Math.round(last * i / 4));
  const busiest = data.reduce((best, d, i) => d.members + d.bot > data[best].members + data[best].bot ? i : best, 0);
  const totals = data.reduce((sum, d) => ({ members: sum.members + d.members, bot: sum.bot + d.bot }), { members: 0, bot: 0 });
  const focus = data[index];
  const labels = { members: "成员", bot: "Bot" };
  const empty = !totals.members && !totals.bot;
  const pointText = `${hourLabel(focus.hour)}，成员 ${focus.members} 条，Bot ${focus.bot} 条`;
  return <section className={group ? "activity" : "station-box activity"} aria-label="群消息趋势">
    <header>
      {group ? <strong>分时走势</strong> : <h2>消息走势</h2>}
      <div className="chart-legend">
        {series.map((name) => <button type="button" key={name} aria-pressed={visible.includes(name)} className={name}
          onClick={() => setOnly(only === name ? null : name)} title={only === name ? "显示全部" : "单独查看" + labels[name]}>
          <i />{labels[name]} <b>{focus[name]}</b>
        </button>)}
      </div>
    </header>
    <div className="chart-time"><span>北京时间 · 按小时</span><time>{hourLabel(focus.hour)}</time></div>
    <div className="chart-frame">
      {[0, 1, 2, 3, 4].map((n) => <span key={n} style={{ top: (n * 25) + "%" }}>{(1 - n / 4) * top}</span>)}
      <div className="plot">
        <svg viewBox="0 0 690 144" preserveAspectRatio="none" role="img"
          aria-label={`最近 ${data.length} 小时：成员消息 ${totals.members} 条，Bot 回复 ${totals.bot} 条`}>
          <defs>{series.map((name) => <linearGradient key={name} id={name + "-gradient"} className={name} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="currentColor" stopOpacity=".23" /><stop offset="100%" stopColor="currentColor" stopOpacity=".015" />
          </linearGradient>)}</defs>
          {[0, 36, 72, 108, 144].map((row) => <path key={row} d={`M0 ${row}H690`} stroke="var(--border)" strokeWidth=".8" strokeDasharray="3 5" />)}
          {visible.map((name) => {
            const line = data.map((v, i) => i === 0 ? "M0 " + y(v[name]) :
              `C${x(i - .5)} ${y(data[i-1][name])},${x(i - .5)} ${y(v[name])},${x(i)} ${y(v[name])}`).join(" ");
            return <g key={name} className={name}>
              <path d={line + "V144H0Z"} fill={`url(#${name}-gradient)`} />
              <path d={line} fill="none" stroke="currentColor" strokeWidth="2.5" vectorEffect="non-scaling-stroke" />
            </g>;
          })}
        </svg>
        {!empty && <>
          <i className="chart-rule" style={{ left: position(index) }} />
          {visible.map((name) => <b key={name} className={name} style={{ left: position(index), top: (y(focus[name]) / 144 * 100) + "%" }} />)}
          <input type="range" min={0} max={last} value={index} aria-label="查看每小时消息" aria-valuetext={pointText}
            onChange={(e) => setCursor(e.currentTarget.valueAsNumber)}
            onPointerMove={(e) => {
              if (e.pointerType !== "mouse") return;
              const box = e.currentTarget.getBoundingClientRect();
              setCursor(Math.max(0, Math.min(last, Math.round((e.clientX - box.left) / box.width * last))));
            }} />
        </>}
        {empty && <span className="plot-empty">这段时间还没有群消息</span>}
        {ticks.map((i) => <small key={i} style={{ left: position(i) }}>
          {data.length > 24 ? data[i].hour.slice(5, 10) : data[i].hour.slice(11, 16)}
        </small>)}
      </div>
    </div>
    {!empty && <footer>
      <button type="button" onClick={() => setCursor(busiest)}>高峰 {hourLabel(data[busiest].hour)} · {data[busiest].bot + data[busiest].members} 条</button>
      <button type="button" disabled={!focus.bot && !focus.members} onClick={() => openHour(focus.hour)}>
        {group ? "查看消息" : "查看分群"} <ArrowRightOutlined />
      </button>
    </footer>}
  </section>;
}
