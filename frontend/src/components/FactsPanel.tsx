import type { AppState } from "../types";
import { fmt, mmss } from "../format";
import { FactsTable, WithdrawTable, EventFeed } from "./Rundown";

export default function FactsPanel({ state }: { state: AppState }) {
  const currentFact = state.facts.find((f) => f.actual_end_sec === null && f.segment_id === state.current?.id);
  const withdrawn = state.segments.filter((s) => s.status === "withdrawn");
  return (
    <div className="facts">
      {currentFact && (
        <section className="card now-fact">
          <div className="card-head">
            <h2>正在播出（事实进行中）</h2>
            <span className="pill live">在播</span>
          </div>
          <div className="kv">
            <span>栏目</span>
            <b>{currentFact.segment_id} {currentFact.title}</b>
          </div>
          <div className="kv">
            <span>计划窗口</span>
            <span>{fmt(currentFact.plan_start_sec)} – {fmt(currentFact.plan_end_sec)}</span>
          </div>
          <div className="kv">
            <span>实际开始</span>
            <b>{fmt(currentFact.actual_start_sec)}</b>
          </div>
          <div className="kv">
            <span>已播</span>
            <b>{mmss(state.elapsed_live_sec)}</b>
          </div>
          <div className="kv">
            <span>采用稿件快照</span>
            <span className="mini">v{currentFact.script_version} / 提纲 v{currentFact.outline_version}</span>
          </div>
        </section>
      )}

      <section className="card">
        <h2>实际播出记录</h2>
        <p className="muted">
          每条事实都保留开播时的计划、实际开始、实际结束与采用稿件快照。计划、准备、事实分开存储，事后不可回写。
        </p>
        <FactsTable state={state} />
      </section>
      {withdrawn.length > 0 && (
        <section className="card">
          <h2>未播去向</h2>
          <WithdrawTable segments={withdrawn} state={state} />
        </section>
      )}
      <section className="card">
        <h2>播控日志</h2>
        <EventFeed state={state} />
      </section>
    </div>
  );
}
