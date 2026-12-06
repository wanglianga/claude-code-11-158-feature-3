import { useState } from "react";
import type { AppState, Segment } from "../types";
import { mmss, SCRIPT_LABEL } from "../format";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

export default function ReporterDesk({ state, run }: { state: AppState; run: Run }) {
  const mine = state.segments.filter(
    (s) => s.owner_id === state.user.id || s.kind === "采访" || s.kind === "连线",
  );
  return (
    <div className="reporter">
      <section className="card">
        <h2>我的稿件</h2>
        <p className="muted">
          提交后由制片人审阅；被退回需按意见重交。已开播/已播段只归档，不再改写已发生事实。
        </p>
      </section>
      {mine.map((s) => (
        <ScriptCard key={s.id} seg={s} state={state} run={run} />
      ))}
    </div>
  );
}

function ScriptCard({ seg, state, run }: { seg: Segment; state: AppState; run: Run }) {
  const [content, setContent] = useState(seg.script_text);
  const [busy, setBusy] = useState(false);
  const readOnly = seg.status === "airing" || seg.status === "aired";
  const isOwner = seg.owner_id === state.user.id;

  async function submit() {
    setBusy(true);
    await run(`/api/segments/${seg.id}/script`, { content });
    setBusy(false);
  }

  async function toggleAudio() {
    await run(`/api/segments/${seg.id}/audio`, { ready: !seg.audio_ready });
  }

  function reload() {
    setContent(seg.script_text);
  }

  return (
    <section className={`card script-card ${readOnly ? "ro" : ""}`}>
      <div className="card-head">
        <h2>
          <b>{seg.id}</b> {seg.title} <span className="kind">{seg.kind}</span>
        </h2>
        <div className="tags">
          <span className={`pill ${seg.script_status === "submitted" ? "ok" : "warn"}`}>
            {SCRIPT_LABEL[seg.script_status]} v{seg.script_version}
          </span>
          <span className={`pill ${seg.audio_ready ? "ok" : "danger"}`}>
            音源 {seg.audio_ready ? "就绪" : "未就绪"}
          </span>
          <span className={`pill ${seg.status === "withdrawn" ? "danger" : "muted"}`}>{statusText(seg)}</span>
          {seg.script_late && <span className="pill danger">迟交稿</span>}
        </div>
      </div>
      {seg.note && seg.script_status === "returned" && (
        <div className="warn-box">制片人退回意见：{seg.note}</div>
      )}
      {seg.status === "withdrawn" && (
        <div className="warn-box">
          该段已撤出，不再播出。稿件保留归档在案。{seg.unplayed_reason}
        </div>
      )}
      {readOnly && seg.status === "airing" && (
        <div className="info-box">该段正在播出：开播时采用的稿件快照已锁定，你新交的稿件仅作后续参考与记录。</div>
      )}
      {readOnly && seg.status === "aired" && (
        <div className="info-box">该段已播出：此处改稿只归档，不改写已发生实际与采用稿。</div>
      )}
      <textarea
        className="textarea"
        value={content}
        rows={Math.min(10, Math.max(4, seg.script_text.split("\n").length + 1))}
        onChange={(e) => setContent(e.target.value)}
        placeholder="在此撰写/粘贴稿件…"
        disabled={!isOwner && !readOnly}
      />
      <div className="row gap">
        {isOwner && (
          <button className="btn btn-primary" disabled={busy || content.trim().length === 0} onClick={submit}>
            {seg.status === "airing" || seg.status === "aired"
              ? "迟交稿归档"
              : seg.status === "withdrawn"
                ? "补交归档"
                : "提交稿件"}
          </button>
        )}
        <button className="btn" onClick={toggleAudio} disabled={!isOwner && state.user.role !== "producer"}>
          {seg.audio_ready ? "标记音源未就绪" : "标记本地音源就绪"}
        </button>
        <button className="btn btn-ghost" onClick={reload}>
          取回服务端当前稿
        </button>
        <span className="muted small">本地音源为模拟，不连接电台设备。</span>
      </div>
    </section>
  );
}

function statusText(s: Segment) {
  if (s.status === "withdrawn") return "已撤出";
  if (s.status === "airing") return "在播";
  if (s.status === "aired") return "已播";
  return `待播 · ${mmss(s.duration_sec)}`;
}
