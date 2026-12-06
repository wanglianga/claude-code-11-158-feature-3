import type { AppState } from "../types";
import { fmt, mmss } from "../format";

export default function ClockBar({ state }: { state: AppState }) {
  const { program } = state;
  const now = program.now_sec;
  const remaining = program.remaining_sec;
  const totalWindow = program.hardpoint_sec - (program.now_sec - (program.hardpoint_sec - remaining));
  const pct = Math.max(0, Math.min(100, (remaining / Math.max(1, 600)) * 100));
  const warn = remaining <= 300;
  const danger = remaining <= 150;

  return (
    <div className="clockbar">
      <div className="clock-main">
        <div className="clock-label">节目时钟</div>
        <div className={`clock-now ${program.clock_running ? "running" : "paused"}`}>
          {fmt(now)}
          {!program.clock_running && <span className="paused-tag">暂停</span>}
        </div>
      </div>
      <div className="clock-side">
        <div className="hardpoint">
          <div className="hardpoint-label">{program.hardpoint_label}</div>
          <div className="hardpoint-time">12:12:00</div>
        </div>
        <div className={`remaining ${danger ? "danger" : warn ? "warn" : ""}`}>
          距硬点 <b>{mmss(remaining)}</b>
        </div>
      </div>
      <div className="clock-track">
        <div className={`clock-fill ${danger ? "danger" : warn ? "warn" : ""}`} style={{ width: `${pct}%` }} />
        <span className="hardpoint-pin">硬点</span>
      </div>
    </div>
  );
}
