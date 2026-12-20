import { useState } from "react";
import { useThemeMode } from "./theme";

export function Wordmark() {
  return <span className="station-wordmark"><i aria-hidden="true" />YawnBot</span>;
}

export function Signal() {
  return <span className="station-signal" aria-hidden="true">
    {[4, 8, 15, 10, 20, 13, 6, 12, 5].map((height, i) =>
      <i key={i} style={{ height, animationDelay: (-i * 0.17) + "s" }} />)}
  </span>;
}

/** 插画与操作区分离。窄屏下与面板同宽，眼睛始终留在裁切区内。 */
export function StudioCover({ channel }: { channel: string }) {
  const { resolved } = useThemeMode();
  const [settled, setSettled] = useState(false);
  return (
    <aside className="studio-cover" aria-hidden="true"
      onPointerMove={(event) => {
        if (event.pointerType !== "mouse" || !settled) return;
        const box = event.currentTarget.getBoundingClientRect();
        const x = (event.clientX - box.left) / box.width - 0.5;
        const y = (event.clientY - box.top) / box.height - 0.5;
        event.currentTarget.style.setProperty("--pan-x", (x * -14) + "px");
        event.currentTarget.style.setProperty("--pan-y", (y * -10) + "px");
      }}
      onPointerLeave={({ currentTarget }) => {
        currentTarget.style.removeProperty("--pan-x");
        currentTarget.style.removeProperty("--pan-y");
      }}>
      <div className="studio-air" onAnimationEnd={() => setSettled(true)} />
      <div className="studio-id"><Wordmark /><span>COASTAL RADIO</span></div>
      <div className="studio-copy">
        <div className="studio-channel"><Signal /> <span key={channel}>{channel}</span></div>
        <strong>ON AIR<span>.</span></strong>
        <div className="studio-tuner"><i /><b /></div>
        <div className="studio-caption"><span>YAWNBOT &nbsp; / &nbsp; 自由频段</span><span>{resolved === "dark" ? "NIGHT" : "DAY"} &nbsp; EDITION</span></div>
      </div>
    </aside>
  );
}
