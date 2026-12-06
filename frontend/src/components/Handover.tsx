import { useState } from "react";
import type { AppState } from "../types";
import { fmt, mmss } from "../format";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

export default function Handover({ state, run }: { state: AppState; run: Run }) {
  const [text, setText] = useState("");
  const open = state.todos.filter((t) => t.status === "open");
  const done = state.todos.filter((t) => t.status === "done");

  return (
    <div className="handover">
      <section className="card">
        <div className="card-head">
          <h2>交班待办</h2>
          <span className="pill warn">{open.length} 项未处理</span>
        </div>
        <p className="muted">
          自动待办来自准备缺项、撤段归档、迟交稿与压缩提纲；开放新增交班事项留给下一班。
        </p>
        {(state.user.role === "producer" || state.user.role === "director") && (
          <div className="row gap">
            <input
              className="input grow"
              placeholder="新增交班事项，例如：与晚间组核对撤出稿"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
            <button
              className="btn btn-primary"
              disabled={text.trim().length === 0}
              onClick={async () => {
                await run("/api/todos", { text, segment_id: null });
                setText("");
              }}
            >
              加入待办
            </button>
          </div>
        )}
      </section>

      <section className="card">
        <h2>待处理</h2>
        {open.length === 0 ? (
          <div className="empty">没有未处理的交班事项。</div>
        ) : (
          <div className="todo-list">
            {open.map((t) => (
              <div key={t.id} className="todo-row">
                <div className="grow">
                  <div className="todo-text">{t.text}</div>
                  <div className="mini muted">
                    {t.segment_id ? `关联 ${t.segment_id} ${t.segment_title ?? ""} · ` : ""}
                    由 {t.creator_name ?? "系统"} 创建于 {fmt(t.created_at_sec)}
                    {t.auto ? " · 自动" : ""}
                  </div>
                </div>
                <button className="btn btn-ghost" onClick={() => run(`/api/todos/${t.id}/done`, {})}>
                  标记完成
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="card">
        <h2>已完成</h2>
        {done.length === 0 ? (
          <div className="empty">暂无已完成事项。</div>
        ) : (
          <div className="todo-list">
            {done.map((t) => (
              <div key={t.id} className="todo-row done">
                <div className="grow">
                  <div className="todo-text">{t.text}</div>
                  <div className="mini muted">
                    {t.segment_id ? `关联 ${t.segment_id} ${t.segment_title ?? ""}` : ""}
                  </div>
                </div>
                <button className="btn btn-ghost" onClick={() => run(`/api/todos/${t.id}/reopen`, {})}>
                  重新打开
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="card">
        <h2>本期快照（交班摘要）</h2>
        <div className="kv">
          <span>已播段</span>
          <b>{state.facts.filter((f) => f.actual_end_sec !== null).length}</b>
        </div>
        <div className="kv">
          <span>撤出段</span>
          <b>{state.segments.filter((s) => s.status === "withdrawn").length}</b>
        </div>
        <div className="kv">
          <span>距硬点剩余</span>
          <b>{mmss(state.program.remaining_sec)}</b>
        </div>
        <div className="kv">
          <span>截止差额</span>
          <b className={state.recovery.gap_sec > 0 ? "bad" : "ok"}>
            {state.recovery.gap_sec > 0 ? mmss(state.recovery.gap_sec) : "0:00"}
          </b>
        </div>
        {state.approvals.length > 0 && (
          <div className="kv">
            <span>最近方案</span>
            <span className="mini">
              {state.approvals[0].mode} · {fmt(state.approvals[0].at_sec)} · {state.approvals[0].note ?? ""}
            </span>
          </div>
        )}
      </section>
    </div>
  );
}
