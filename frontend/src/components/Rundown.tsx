import type { AppState, Segment } from "../types";
import { fmt, mmss, SCRIPT_LABEL, OUTLINE_LABEL } from "../format";

export default function Rundown({ state }: { state: AppState }) {
  const withdrawn = state.segments.filter((s) => s.status === "withdrawn");
  const planned = state.schedule;

  return (
    <div className="rundown">
      <section>
        <h2>串联单 · {state.program.air_date} · {state.program.title}</h2>
        <p className="muted">
          已播事实与接下来的计划分开显示；计划段按当前时钟顺序推算开始结束，硬点后不可顺延。
        </p>
        <TimelineTable segments={planned} nowSec={state.program.now_sec} state={state} />
      </section>

      <section>
        <h2>已播内容（不可改写的事实）</h2>
        <FactsTable state={state} />
      </section>

      {withdrawn.length > 0 && (
        <section>
          <h2>已撤出 / 未播去向</h2>
          <WithdrawTable segments={withdrawn} state={state} />
        </section>
      )}

      <section>
        <h2>交班待办摘要</h2>
        {state.todos.filter((t) => t.status === "open").length === 0 ? (
          <div className="empty">没有未处理的交班待办。</div>
        ) : (
          <div className="todo-list">
            {state.todos.filter((t) => t.status === "open").map((t) => (
              <div key={t.id} className="todo-row">
                <div className="grow">
                  <div className="todo-text">{t.text}</div>
                  <div className="mini muted">
                    {t.segment_id ? `关联 ${t.segment_id} ${t.segment_title ?? ""} · ` : ""}
                    由 {t.creator_name ?? "系统"} 创建 · {t.auto ? "自动待办" : "人工待办"}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <h2>节目进展</h2>
        <EventFeed state={state} />
      </section>
    </div>
  );
}

function TimelineTable({
  segments, nowSec, state,
}: { segments: Segment[]; nowSec: number; state: AppState }) {
  if (segments.length === 0) {
    return <div className="empty">没有待播计划段。</div>;
  }
  return (
    <table className="table">
      <thead>
        <tr>
          <th>序</th>
          <th>编号 / 栏目</th>
          <th>预计开始</th>
          <th>预计结束</th>
          <th>时长</th>
          <th>稿件</th>
          <th>音源</th>
          <th>提纲</th>
          <th>负责</th>
        </tr>
      </thead>
      <tbody>
        {segments.map((s, i) => {
          const past = (s.plan_start_sec ?? 0) < nowSec && s.status === "planned";
          return (
            <tr key={s.id} className={s.status === "airing" ? "row-airing" : ""}>
              <td>{i + 1}</td>
              <td>
                <span className={`kind kind-${s.kind}`}>{s.kind}</span>
                <b>{s.id}</b> {s.title}
                {s.must_play && <span className="tag hard">必播</span>}
                {s.can_withdraw && <span className="tag soft">可撤</span>}
                {s.compressible && <span className="tag comp">可压缩</span>}
              </td>
              <td className={past ? "late" : ""}>
                {fmt(s.plan_start_sec)}
                {past && <span className="late-tag">已过计划点</span>}
              </td>
              <td>{fmt(s.plan_end_sec)}</td>
              <td>
                {mmss(s.duration_sec)}
                {s.duration_sec !== s.expected_sec && <span className="muted"> / 原 {mmss(s.expected_sec)}</span>}
              </td>
              <td>
                <span className={s.script_status === "submitted" ? "ok" : "bad"}>
                  {SCRIPT_LABEL[s.script_status]}
                </span>
                {s.script_status === "returned" && <div className="mini bad">{s.note ?? "已退回"}</div>}
              </td>
              <td>
                <span className={s.audio_ready ? "ok" : "bad"}>{s.audio_ready ? "已就绪" : "未就绪"}</span>
              </td>
              <td>
                <span className={s.outline_status === "confirmed" ? "ok" : "bad"}>
                  {OUTLINE_LABEL[s.outline_status]}
                </span>
                {outlineDur(s)} {s.outline_diff.length > 0 && <span className="tag comp">改 {s.outline_diff.length} 处</span>}
              </td>
              <td>{owner(state, s)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function outlineDur(s: Segment) {
  const total = s.outline_points.reduce((a, p) => a + p.sec, 0);
  return total ? <div className="mini muted">提纲合计 {mmss(total)} / 段 {mmss(s.duration_sec)}</div> : null;
}

function owner(state: AppState, s: Segment) {
  return <span className="mini">{s.owner_id === "host-1" ? "主持" : "记者"} {s.owner_id}</span>;
}

export function FactsTable({ state }: { state: AppState }) {
  const rows = state.facts.filter((f) => f.actual_end_sec !== null);
  return (
    <table className="table compact">
      <thead>
        <tr>
          <th>序</th>
          <th>栏目</th>
          <th>计划</th>
          <th>实际开始</th>
          <th>实际结束</th>
          <th>实际时长</th>
          <th>与计划</th>
          <th>采用稿件</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((f) => {
          const planned = f.plan_end_sec - f.plan_start_sec;
          const actual = (f.actual_end_sec ?? 0) - (f.actual_start_sec ?? 0);
          const diff = actual - planned;
          return (
            <tr key={f.id}>
              <td>{f.seq}</td>
              <td>
                <b>{f.segment_id}</b> {f.title}
              </td>
              <td>
                {fmt(f.plan_start_sec)}–{fmt(f.plan_end_sec)}
              </td>
              <td>{fmt(f.actual_start_sec)}</td>
              <td>{fmt(f.actual_end_sec)}</td>
              <td>{mmss(actual)}</td>
              <td className={diff > 0 ? "bad" : diff < 0 ? "warn" : "ok"}>
                {diff > 0 ? `多播 ${mmss(diff)}` : diff < 0 ? `少播 ${mmss(-diff)}` : "准点"}
              </td>
              <td className="mini muted">稿 v{f.script_version} / 纲 v{f.outline_version}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function WithdrawTable({ segments, state }: { segments: Segment[]; state: AppState }) {
  return (
    <table className="table compact">
      <thead>
        <tr>
          <th>编号 / 栏目</th>
          <th>原计划时长</th>
          <th>未播原因</th>
          <th>稿件去向</th>
          <th>音源</th>
        </tr>
      </thead>
      <tbody>
        {segments.map((s) => (
          <tr key={s.id}>
            <td>
              <b>{s.id}</b> {s.title}
            </td>
            <td>{mmss(s.duration_sec)}</td>
            <td className="mini">{s.unplayed_reason ?? s.withdrawal_reason ?? "—"}</td>
            <td className="mini">
              保留归档（稿件 v{s.script_version}），{SCRIPT_LABEL[s.script_status]}
            </td>
            <td className="mini">{s.audio_ready ? "已就绪（不播）" : "未就绪"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function EventFeed({ state }: { state: AppState }) {
  const items = [...state.events].reverse();
  return (
    <div className="feed">
      {items.map((e) => (
        <div key={e.id} className={`feed-item t-${e.type}`}>
          <div className="feed-time">{fmt(e.at_sec)}</div>
          <div className="feed-body">
            <span className="feed-actor">{e.actor_name ?? "系统"}</span>
            <span className="feed-msg">{e.message}</span>
          </div>
        </div>
      ))}
    </div>
  );
}
