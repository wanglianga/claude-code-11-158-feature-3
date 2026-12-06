import { useEffect, useState } from "react";
import type { AppState, OutlinePoint, Segment } from "../types";
import { fmt, mmss, OUTLINE_LABEL } from "../format";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

export default function HostDesk({ state, run }: { state: AppState; run: Run }) {
  const current = state.current;
  const upcoming = state.schedule;
  return (
    <div className="host">
      {current && (
        <section className="card current-host">
          <div className="card-head">
            <h2>当前播出</h2>
            <span className="pill ok">在播</span>
          </div>
          <div className="muted">
            {current.id} {current.title} · 预计结束 {fmt(current.plan_end_sec)} · 已播{" "}
            {mmss(state.elapsed_live_sec)}
          </div>
          <pre className="outline-preview">{current.outline_text || "（无提纲）"}</pre>
        </section>
      )}
      {upcoming.length === 0 && <div className="empty">没有待准备的主持提纲。</div>}
      {upcoming.map((s) => (
        <OutlineCard key={`${s.id}-${s.outline_version}-${s.duration_sec}`} seg={s} state={state} run={run} />
      ))}
      <section className="card">
        <h2>准备视图说明</h2>
        <p className="muted">
          提纲合计须与当前段时长一致才能确认。段被制片人压缩后，需按新的时长删减/改写提纲并重新确认；
          提纲未确认前该段不能开播。
        </p>
      </section>
    </div>
  );
}

function OutlineCard({ seg, state, run }: { seg: Segment; state: AppState; run: Run }) {
  const [points, setPoints] = useState<OutlinePoint[]>(
    seg.outline_points.length ? seg.outline_points : [{ key: "p1", label: "要点 1", sec: seg.duration_sec }],
  );
  const [text, setText] = useState(seg.outline_text);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setPoints(seg.outline_points.length ? seg.outline_points : [{ key: "p1", label: "要点 1", sec: seg.duration_sec }]);
    setText(seg.outline_text);
  }, [seg.outline_version, seg.duration_sec]);

  const total = points.reduce((a, p) => a + p.sec, 0);
  const matches = total === seg.duration_sec;
  const diff = seg.outline_diff;

  function update(i: number, patch: Partial<OutlinePoint>) {
    setPoints((pts) => pts.map((p, idx) => (idx === i ? { ...p, ...patch } : p)));
  }
  function removePoint(i: number) {
    setPoints((pts) => pts.filter((_, idx) => idx !== i));
  }
  function addPoint() {
    setPoints((pts) => [...pts, { key: `p${pts.length + 1}`, label: "新增要点", sec: 0 }]);
  }

  const body = { text, points };

  async function save() {
    setBusy(true);
    await run(`/api/segments/${seg.id}/outline`, body);
    setBusy(false);
  }
  async function confirm() {
    setBusy(true);
    await run(`/api/segments/${seg.id}/outline/confirm`, body);
    setBusy(false);
  }

  return (
    <section className={`card outline-card ${seg.outline_status === "needs_reconfirm" ? "needs" : ""}`}>
      <div className="card-head">
        <h2>
          <b>{seg.id}</b> {seg.title} <span className="kind">{seg.kind}</span>
        </h2>
        <div className="tags">
          <span className={`pill ${seg.outline_status === "confirmed" ? "ok" : "warn"}`}>
            {OUTLINE_LABEL[seg.outline_status]}
          </span>
          {seg.outline_status === "needs_reconfirm" && <span className="pill danger">需主持重新确认</span>}
          <span className="mini muted">段时长 {mmss(seg.duration_sec)}</span>
        </div>
      </div>
      {seg.outline_status === "needs_reconfirm" && (
        <div className="warn-box">
          制片人已批准压缩：{mmss(seg.expected_sec)} → {mmss(seg.duration_sec)}。
          请按下列 {diff.length} 处改动修改提纲，合计须为 {mmss(seg.duration_sec)} 后重新确认。
          <div className="diff-list">
            {diff.map((c) => (
              <div key={c.key}>
                · {c.label}：{mmss(c.old_sec)} → {mmss(c.new_sec)} {c.removed && <span className="tag soft">整段删去</span>}
              </div>
            ))}
          </div>
        </div>
      )}
      <textarea className="textarea" rows={3} value={text} onChange={(e) => setText(e.target.value)} />
      <table className="table compact">
        <thead>
          <tr>
            <th>要点</th>
            <th>时长（秒）</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {points.map((p, i) => (
            <tr key={p.key + i}>
              <td>
                <input className="input" value={p.label} onChange={(e) => update(i, { label: e.target.value })} />
              </td>
              <td>
                <input
                  className="input num"
                  type="number"
                  min={0}
                  value={p.sec}
                  onChange={(e) => update(i, { sec: Number(e.target.value) })}
                />
              </td>
              <td>
                <button className="btn btn-ghost" onClick={() => removePoint(i)}>
                  删
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="row gap">
        <button className="btn btn-ghost" onClick={addPoint}>
          加一处
        </button>
        <span className={`total ${matches ? "ok" : "bad"}`}>
          提纲合计 {mmss(total)} / 段 {mmss(seg.duration_sec)}
          {!matches && "（不一致，不能确认）"}
        </span>
      </div>
      <div className="row gap">
        <button className="btn" onClick={save} disabled={busy}>
          保存提纲
        </button>
        <button className="btn btn-primary" onClick={confirm} disabled={busy || !matches}>
          确认提纲
        </button>
      </div>
    </section>
  );
}
