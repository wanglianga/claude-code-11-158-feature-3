import { useState } from "react";
import type { AppState, Segment } from "../types";
import { fmt, mmss } from "../format";

const SCRIPT_SHORT: Record<string, string> = { draft: "草稿", submitted: "已交稿", returned: "已退回" };

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

export default function ProducerDesk({ state, run }: { state: AppState; run: Run }) {
  const rec = state.recovery;
  const [note, setNote] = useState("");
  const [withdrawIds, setWithdrawIds] = useState<string[]>(
    rec.withdraw_candidates.filter((c) => c.can_withdraw && !c.must_play).map((c) => c.id),
  );
  const [manual, setManual] = useState<Record<string, number>>({});
  const [manualWithdraw, setManualWithdraw] = useState<string[]>([]);
  const [returnNotes, setReturnNotes] = useState<Record<string, string>>({});

  const planned = state.schedule;
  const canOverride = rec.unrecoverable;

  function toggle(list: string[], id: string, setter: (v: string[]) => void) {
    setter(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  }

  async function approveCompress() {
    await run("/api/recovery/approve", { mode: "compress", note: note || null });
  }

  async function approveWithdraw() {
    if (withdrawIds.length === 0) return;
    await run("/api/recovery/approve", { mode: "withdraw", withdraw_ids: withdrawIds, note: note || null });
  }

  async function approveManual() {
    const durations = planned
      .filter((s) => !manualWithdraw.includes(s.id))
      .map((s) => ({ id: s.id, duration_sec: manual[s.id] ?? s.duration_sec }));
    if (durations.length === 0) return;
    await run("/api/recovery/manual", { durations, withdraw_ids: manualWithdraw, note: note || null });
  }

  const proposal = rec.proposal;

  return (
    <div className="producer">
      <section className={`recovery-hero ${canOverride ? "unrecoverable" : rec.gap_sec > 0 ? "gap" : "okay"}`}>
        <div className="rec-top">
          <div>
            <h2>硬点恢复</h2>
            <div className="rec-numbers">
              <div>
                <span>距硬点剩余</span>
                <b>{mmss(rec.remaining_sec)}</b>
              </div>
              <div>
                <span>剩余计划合计</span>
                <b>{mmss(rec.total_sec)}</b>
              </div>
              <div className={rec.gap_sec > 0 ? "bad" : rec.gap_sec < 0 ? "warn" : "ok"}>
                <span>{rec.gap_sec < 0 ? "距硬点空档" : "截止差额"}</span>
                <b>{rec.gap_sec > 0 ? `+${mmss(rec.gap_sec)}` : rec.gap_sec < 0 ? mmss(-rec.gap_sec) : "0:00"}</b>
              </div>
              <div>
                <span>必播最短合计</span>
                <b>{mmss(rec.must_min_sec)}</b>
              </div>
            </div>
          </div>
          <div className="rec-badge">
            {canOverride ? (
              <span className="pill danger">无法恢复</span>
            ) : rec.gap_sec > 0 ? (
              <span className="pill warn">需恢复建议</span>
            ) : (
              <span className="pill ok">已落在截止内</span>
            )}
          </div>
        </div>
        {canOverride && (
          <div className="override-box">
            <b>无法恢复：</b>
            {rec.unrecoverable_reason}
            <div className="muted">
              应用不会自动删必播或缩短到低于最短时长；须由导播在「导播控制」提交临时处置申请，制片人在此受理。
            </div>
            {state.program.override_requested === 1 && (
              <div className="override-pending">
                <span>
                  导播 {state.program.override_by} 已申请：{state.program.override_reason}
                </span>
                <button className="btn btn-dark" onClick={() => run("/api/override/ack")}>
                  受理临时处置
                </button>
              </div>
            )}
          </div>
        )}
        <div className="muted small">{rec.mode_note}</div>
      </section>

      {!canOverride && rec.gap_sec > 0 && (
        <section className="card proposal">
          <div className="card-head">
            <h2>自动建议：分摊压缩</h2>
            <span className={`pill ${proposal.feasible ? "ok" : "warn"}`}>
              {proposal.feasible ? "可行" : "不可行"}
            </span>
          </div>
          <p className="muted">
            {proposal.summary}
            {proposal.feasible && proposal.total_after_sec !== undefined && (
              <>
                {" "}新计划合计 {mmss(proposal.total_after_sec)}，差额 {mmss(proposal.gap_after_sec ?? 0)}。
                {' '}保留 {proposal.present_count} 个栏目，主持人需改 <b>{proposal.outline_change_count}</b> 处提纲。
              </>
            )}
          </p>
          {proposal.reason && <div className="warn-box">{proposal.reason}</div>}
          <table className="table compact">
            <thead>
              <tr>
                <th>栏目</th>
                <th>原计划</th>
                <th>压缩后</th>
                <th>压缩</th>
                <th>预计开始–结束</th>
                <th>提纲改动</th>
              </tr>
            </thead>
            <tbody>
              {proposal.items.map((it) => (
                <tr key={it.id}>
                  <td>
                    <b>{it.id}</b> {it.title}
                    {it.must_play && <span className="tag hard">必播</span>}
                    {it.preserved_full && <span className="tag soft">整段保留</span>}
                  </td>
                  <td>{mmss(it.from_sec)}</td>
                  <td className={it.cut_sec > 0 ? "bad" : ""}>{mmss(it.to_sec)}</td>
                  <td>{it.cut_sec > 0 ? `-${mmss(it.cut_sec)}` : "—"}</td>
                  <td className="mini">{fmt(it.plan_start_sec)}–{fmt(it.plan_end_sec)}</td>
                  <td className="mini">
                    {it.changes.length === 0
                      ? "无需改动"
                      : it.changes.map((c) => (
                          <div key={c.key}>
                            {c.label}: {mmss(c.old_sec)} → {mmss(c.new_sec)}
                            {c.removed && <span className="tag soft">删去</span>}
                          </div>
                        ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="approve-bar">
            <input
              className="input"
              placeholder="批准备注（可选）"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
            <button
              className="btn btn-primary"
              disabled={!proposal.feasible}
              onClick={approveCompress}
            >
              批准压缩建议
            </button>
          </div>
          <div className="muted small">
            批准后，被压缩段的主持提纲标记为「需重新确认」，主持人确认新版提纲后该段才能开播。
          </div>
        </section>
      )}

      {!canOverride && (
        <section className="card proposal">
          <div className="card-head">
            <h2>整段撤出方案</h2>
            <span className="muted">其余栏目维持完整讲述</span>
          </div>
          <p className="muted">
            勾选允许撤出的段（必播段不可撤）。撤出后稿件保留归档，记为未播并写明原因。
          </p>
          <div className="withdraw-grid">
            {planned.map((s) => {
              const allowed = s.can_withdraw && !s.must_play;
              return (
                <label key={s.id} className={`withdraw-item ${allowed ? "" : "disabled"}`}>
                  <input
                    type="checkbox"
                    disabled={!allowed}
                    checked={withdrawIds.includes(s.id) && allowed}
                    onChange={() => toggle(withdrawIds, s.id, setWithdrawIds)}
                  />
                  <span>
                    <b>{s.id}</b> {s.title} · {mmss(s.duration_sec)}
                  </span>
                  {s.must_play && <span className="tag hard">必播不可撤</span>}
                  {s.can_withdraw && <span className="tag soft">可撤</span>}
                </label>
              );
            })}
          </div>
          <div className="total-line">
            保留合计：{" "}
            <b>
              {mmss(
                planned.filter((s) => !withdrawIds.includes(s.id)).reduce((a, s) => a + s.duration_sec, 0),
              )}
            </b>{" "}
            / 剩余 {mmss(rec.remaining_sec)}
          </div>
          <div className="approve-bar">
            <button className="btn btn-dark" disabled={withdrawIds.length === 0} onClick={approveWithdraw}>
              批准撤出选择
            </button>
          </div>
        </section>
      )}

      {!canOverride && (
        <section className="card proposal">
          <div className="card-head">
            <h2>手工调整合法组合</h2>
            <span className="muted">可压缩段在最短与当前时长之间调整，也可配合撤段</span>
          </div>
          <table className="table compact">
            <thead>
              <tr>
                <th>撤出</th>
                <th>栏目</th>
                <th>当前时长</th>
                <th>最短</th>
                <th>新时长（秒）</th>
              </tr>
            </thead>
            <tbody>
              {planned.map((s) => (
                <tr key={s.id}>
                  <td>
                    <input
                      type="checkbox"
                      disabled={!s.can_withdraw || s.must_play}
                      checked={manualWithdraw.includes(s.id)}
                      onChange={() => toggle(manualWithdraw, s.id, setManualWithdraw)}
                    />
                  </td>
                  <td>
                    <b>{s.id}</b> {s.title}
                  </td>
                  <td>{mmss(s.duration_sec)}</td>
                  <td>{mmss(s.min_sec)}</td>
                  <td>
                    <input
                      className="input num"
                      type="number"
                      min={s.min_sec}
                      max={s.expected_sec}
                      value={manual[s.id] ?? s.duration_sec}
                      disabled={manualWithdraw.includes(s.id) || !s.compressible}
                      onChange={(e) =>
                        setManual((m) => ({ ...m, [s.id]: Number(e.target.value) }))
                      }
                    />
                    {!s.compressible && <span className="mini muted">不可压缩</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="approve-bar">
            <button className="btn btn-dark" onClick={approveManual}>
              提交手工组合
            </button>
            <span className="muted small">合计必须正好等于剩余时间，否则会被拒绝（不留空档、不假装准点）。</span>
          </div>
        </section>
      )}

      <section className="card">
        <div className="card-head">
          <h2>稿件审核与退回</h2>
          <span className="muted small">退回意见会出现在记者端；已开播/已播稿只归档</span>
        </div>
        <table className="table compact">
          <thead>
            <tr><th>栏目</th><th>稿件</th><th>状态</th><th>退回意见</th><th>操作</th></tr>
          </thead>
          <tbody>
            {state.segments
              .filter((sg) => sg.status === "planned" || sg.status === "airing")
              .map((sg) => (
                <tr key={sg.id}>
                  <td><b>{sg.id}</b> {sg.title}</td>
                  <td className="mini muted">v{sg.script_version} · {sg.script_status === "submitted" ? "已交稿" : sg.script_status === "returned" ? "已退回" : "草稿"}</td>
                  <td>
                    <span className={sg.script_status === "submitted" ? "ok" : "bad"}>
                      {SCRIPT_SHORT[sg.script_status]}
                    </span>
                  </td>
                  <td>
                    <input
                      className="input"
                      placeholder="退回原因，如：导语需重写"
                      value={returnNotes[sg.id] ?? ""}
                      disabled={sg.status === "airing"}
                      onChange={(e) => setReturnNotes({ ...returnNotes, [sg.id]: e.target.value })}
                    />
                  </td>
                  <td>
                    <button
                      className="btn btn-ghost"
                      disabled={sg.status === "airing" || sg.script_status !== "submitted"}
                      onClick={() => run(`/api/segments/${sg.id}/script/return`, {
                        note: returnNotes[sg.id] || "请按制片意见修改后重交",
                      })}
                    >
                      退回稿件
                    </button>
                  </td>
                </tr>
              ))}
          </tbody>
        </table>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>调整待播顺序</h2>
          <span className="muted small">在播段与已播事实不可移动</span>
        </div>
        <table className="table compact">
          <thead>
            <tr>
              <th>序</th><th>栏目</th><th>时长</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {planned.map((s, i) => (
              <tr key={s.id}>
                <td>{i + 1}</td>
                <td>
                  <b>{s.id}</b> {s.title}
                  {s.must_play && <span className="tag hard">必播</span>}
                </td>
                <td>{mmss(s.duration_sec)}</td>
                <td>
                  <button
                    className="btn btn-ghost"
                    disabled={i === 0}
                    onClick={() => run("/api/plan/reorder", {
                      ordered_ids: move([...planned.map((x) => x.id)], i, i - 1),
                    })}
                  >
                    ↑ 上移
                  </button>
                  <button
                    className="btn btn-ghost"
                    disabled={i === planned.length - 1}
                    onClick={() => run("/api/plan/reorder", {
                      ordered_ids: move([...planned.map((x) => x.id)], i, i + 1),
                    })}
                  >
                    ↓ 下移
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>已批准方案</h2>
        </div>
        {state.approvals.length === 0 ? (
          <div className="empty">尚无恢复方案被批准。</div>
        ) : (
          <div className="approval-list">
            {state.approvals.map((a) => (
              <div key={a.id} className="approval-row">
                <span className={`pill ${a.mode === "override" ? "danger" : "ok"}`}>
                  {a.mode === "compress" ? "压缩" : a.mode === "withdraw" ? "撤出" : a.mode === "manual" ? "手工" : "临时处置"}
                </span>
                <span className="mini">{fmt(a.at_sec)}</span>
                <span className="grow">{describeApproval(a)}</span>
                <span className="mini muted">{a.note}</span>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

function move(ids: string[], from: number, to: number): string[] {
  const copy = [...ids];
  const [item] = copy.splice(from, 1);
  copy.splice(to, 0, item);
  return copy;
}

function describeApproval(a: { mode: string; summary: Record<string, unknown>; items: any[] }) {
  if (a.mode === "compress") {
    return `压缩后合计 ${mmss(Number(a.summary.total_after) || 0)}，提纲改动 ${
      a.summary.outline_change_count ?? 0
    } 处，差额 ${mmss(Number(a.summary.gap_before) || 0)}`;
  }
  if (a.mode === "withdraw" || a.mode === "manual") {
    const titles = (a.items as any[]).map((i) => `${i.id} ${i.title}`).join("、");
    return `撤出 ${titles || "无"}；保留 ${a.summary.present_count ?? "?"} 段合计 ${mmss(
      Number(a.summary.total_after) || 0,
    )}`;
  }
  const reason = (a.summary as any).reason as string | undefined;
  return `受理临时处置：${reason ?? ""}`;
}
