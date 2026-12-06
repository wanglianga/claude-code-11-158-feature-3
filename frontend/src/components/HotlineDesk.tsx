import { useState } from "react";
import type { AppState, ChannelItem, HotlineCall, HotlineState, ReviewItem } from "../types";
import { mmss } from "../format";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

const CALL_STATUS_CN: Record<string, string> = {
  queued: "排队待接",
  connected: "接入中",
  disconnected: "已断开",
  rejected: "已拒接",
  ended: "已结束",
};

const KIND_CN: Record<string, string> = { host: "主持", caller: "来电", filler: "台号" };

function ss(sec: number | null | undefined): string {
  if (sec === null || sec === undefined) return "--";
  return `T+${Math.round(sec)}s`;
}

export default function HotlineDesk({ state, run }: { state: AppState; run: Run }) {
  const hl = state.hotline;
  const role = state.user.role;
  const canOperate = role === "operator" || role === "director";
  const canSafety = role === "safety";
  const canHost = role === "host" || role === "director";

  return (
    <div className="hotline">
      <HotlineHeader hl={hl} />

      {hl.safety_hold && (
        <section className="card hold-banner">
          <b>安全冻结：</b>检测到迟发现暴露，已停掉该通话后续并交编辑处置。暴露事实保留，不伪造撤回。
          {(canSafety || role === "producer" || role === "director") && (
            <HoldRelease run={run} />
          )}
        </section>
      )}

      {canOperate && <ClockControl hl={hl} run={run} />}
      {role === "operator" && <OperatorPanel hl={hl} run={run} />}
      {canSafety && <SafetyPanel hl={hl} run={run} />}
      {canHost && <HostPanel hl={hl} run={run} />}

      <Timeline hl={hl} privileged={hl.privileged} />
      <ReviewPanel review={hl.review} run={run} role={role} />
      <ActionLog hl={hl} />
    </div>
  );
}

function HotlineHeader({ hl }: { hl: HotlineState }) {
  return (
    <section className="card hl-header">
      <div className="hl-head-row">
        <div>
          <h2>热线安全播出 · 分路 10 秒延时</h2>
          <p className="muted small">{hl.review.architecture_note}</p>
        </div>
        <div className="hl-clock">
          <div className="hl-clock-label">热线服务端时钟</div>
          <div className={`hl-clock-now ${hl.clock_running ? "running" : "paused"}`}>{ss(hl.now_sec)}</div>
          <div className="mini muted">{hl.clock_running ? "走动中（刷新/关闭网页不停）" : "已暂停"}</div>
        </div>
      </div>
      <div className="hl-status-tags">
        <span className={`pill ${hl.safety_online ? "ok" : "danger"}`}>
          安全员{hl.safety_online ? "在线观察" : "离线/无人（默认阻断补台号）"}
        </span>
        {hl.safety_hold && <span className="pill danger">安全冻结中</span>}
        {hl.hotline_ended && <span className="pill muted">节目已结束</span>}
        <span className="pill ok">
          当前通话：{hl.connected_call_no ?? "无"}
        </span>
        <span className="mini muted">空缺填充：{hl.filler_text}</span>
      </div>
    </section>
  );
}

function ClockControl({ hl, run }: { hl: HotlineState; run: Run }) {
  return (
    <section className="card">
      <div className="card-head">
        <h2>服务端时钟控制（导播/接线）</h2>
        <span className={`pill ${hl.clock_running ? "ok" : "warn"}`}>
          {hl.clock_running ? "走动中" : "暂停"}
        </span>
      </div>
      <div className="row gap">
        <button className="btn btn-primary" disabled={hl.clock_running || hl.hotline_ended}
          onClick={() => run("/api/hotline/clock/start", {})}>
          开始走动
        </button>
        <button className="btn" disabled={!hl.clock_running}
          onClick={() => run("/api/hotline/clock/pause", {})}>
          暂停
        </button>
        <span className="muted small">暂停时手动推进，演练确定时间线：</span>
        {[1, 5, 10].map((n) => (
          <button key={n} className="btn" disabled={hl.clock_running || hl.hotline_ended}
            onClick={() => run("/api/hotline/clock/advance", { seconds: n })}>
            +{n} 秒
          </button>
        ))}
        <button className="btn btn-danger" disabled={hl.hotline_ended}
          onClick={() => { if (window.confirm("结束热线节目？未播出缓冲将全部处理并生成复盘。")) run("/api/hotline/end", {}); }}>
          结束节目并复盘
        </button>
      </div>
    </section>
  );
}

function OperatorPanel({ hl, run }: { hl: HotlineState; run: Run }) {
  const [name, setName] = useState("");
  const [topic, setTopic] = useState("");
  const [contact, setContact] = useState("");
  const [callerText, setCallerText] = useState("");

  async function register() {
    if (!name.trim()) return;
    await run("/api/hotline/calls", {
      display_name: name.trim(), topic: topic.trim(), contact_real: contact.trim(),
    });
    setName(""); setTopic(""); setContact("");
  }

  async function sendCaller() {
    if (!callerText.trim() || !hl.connected_call_id) return;
    await run("/api/hotline/caller-text", {
      call_id: hl.connected_call_id, text: callerText.trim(),
    });
    setCallerText("");
  }

  return (
    <>
      <section className="card">
        <h2>接线登记（真实联系方式仅本岗可见）</h2>
        <div className="hl-form">
          <input className="input" placeholder="公开称呼（对主持可见）" value={name}
            onChange={(e) => setName(e.target.value)} />
          <input className="input" placeholder="获准话题（对主持可见）" value={topic}
            onChange={(e) => setTopic(e.target.value)} />
          <input className="input" placeholder="真实联系方式（仅接线岗，不送主持）" value={contact}
            onChange={(e) => setContact(e.target.value)} />
          <button className="btn btn-primary" onClick={register} disabled={!name.trim()}>
            登记来电
          </button>
        </div>
      </section>

      <section className="card">
        <h2>接线队列与同意</h2>
        <table className="table compact">
          <thead>
            <tr>
              <th>通话号</th><th>公开称呼</th><th>获准话题</th><th>真实联系方式</th>
              <th>同意</th><th>状态</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {hl.calls.map((c) => <QueueRow key={c.id} c={c} run={run} />)}
          </tbody>
        </table>
      </section>

      <section className="card">
        <h2>录入来电一秒文本（进入 10 秒观察缓冲）</h2>
        <p className="muted small">
          仅对当前接入中、同意有效且未冻结的通话录入；安全员离线时原文留档但默认阻断补台号。
        </p>
        <div className="row gap">
          <input className="input grow" placeholder={`向 ${hl.connected_call_no ?? "无"} 录入本秒来电内容`}
            value={callerText} onChange={(e) => setCallerText(e.target.value)}
            disabled={!hl.connected_call_id} />
          <button className="btn btn-primary" onClick={sendCaller}
            disabled={!hl.connected_call_id || !callerText.trim()}>
            录来电（当前秒）
          </button>
        </div>
      </section>
    </>
  );
}

function QueueRow({ c, run }: { c: HotlineCall; run: Run }) {
  const terminal = ["disconnected", "rejected", "ended"].includes(c.status);
  return (
    <tr>
      <td><b>{c.call_no}</b></td>
      <td>{c.display_name}</td>
      <td>{c.topic || "—"}</td>
      <td className="mono">{c.contact_real ?? "（无权查看）"}</td>
      <td>
        {c.consent && !c.consent_withdrawn ? (
          <span className="pill ok">已同意</span>
        ) : (
          <span className="pill danger">{c.consent_withdrawn ? "已撤回" : "未同意"}</span>
        )}
      </td>
      <td><span className="mini">{CALL_STATUS_CN[c.status]}</span></td>
      <td>
        <div className="row gap">
          {!terminal && (
            <>
              <button className="btn btn-ghost"
                onClick={() => run("/api/hotline/calls/consent", { call_id: c.id, consent: true })}>
                同意
              </button>
              <button className="btn btn-ghost"
                onClick={() => run("/api/hotline/calls/consent", { call_id: c.id, consent: false })}>
                撤回
              </button>
              <button className="btn btn-primary" disabled={c.status === "connected"}
                onClick={() => run("/api/hotline/calls/connect", { call_id: c.id })}>
                接入
              </button>
              <button className="btn btn-danger"
                onClick={() => run("/api/hotline/calls/disconnect", { call_id: c.id, reason: "接线岗挂断" })}>
                断开
              </button>
            </>
          )}
          {terminal && <span className="mini muted">终态，不可再接入</span>}
        </div>
      </td>
    </tr>
  );
}

function SafetyPanel({ hl, run }: { hl: HotlineState; run: Run }) {
  const [sameCall, setSameCall] = useState(true);
  const [consentOk, setConsentOk] = useState(true);
  const [note, setNote] = useState("");

  return (
    <>
      <section className="card">
        <div className="card-head">
          <h2>安全观察岗</h2>
          <span className={`pill ${hl.safety_online ? "ok" : "danger"}`}>
            {hl.safety_online ? "在线" : "离线"}
          </span>
        </div>
        <div className="row gap">
          <button className="btn btn-danger" disabled={!hl.safety_online}
            onClick={() => run("/api/hotline/safety/offline", {})}>
            置离线（无人观察，新内容默认阻断）
          </button>
          <label className="mini muted">
            <input type="checkbox" checked={sameCall} onChange={(e) => setSameCall(e.target.checked)} />
            确认仍在本次通话
          </label>
          <label className="mini muted">
            <input type="checkbox" checked={consentOk} onChange={(e) => setConsentOk(e.target.checked)} />
            确认连线同意仍有效
          </label>
          <button className="btn btn-primary" disabled={hl.safety_online || !hl.connected_call_id}
            onClick={() => run("/api/hotline/safety/online", {
              call_id: hl.connected_call_id, confirm_same_call: sameCall, confirm_consent: consentOk,
            })}>
            双确认后恢复观察
          </button>
        </div>
      </section>

      <section className="card">
        <h2>10 秒观察缓冲（释放前标记即切除，补预批准台号）</h2>
        {hl.buffered.length === 0 && <div className="empty">当前没有观察中的来电片段。</div>}
        <table className="table compact">
          <thead>
            <tr><th>通话号</th><th>产生秒</th><th>到期释放秒</th><th>原文</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            {hl.buffered.map((s) => (
              <tr key={s.id}>
                <td>{s.call_no}</td>
                <td>{ss(s.origin_sec)}</td>
                <td>{ss(s.origin_sec + hl.delay_sec)}</td>
                <td className="mono">{s.text}</td>
                <td>
                  {s.cut ? <span className="pill danger">已标记切除</span>
                    : <span className="pill warn">观察中</span>}
                </td>
                <td>
                  <button className="btn btn-danger" disabled={!!s.cut}
                    onClick={() => run("/api/hotline/flag", { segment_id: s.id, reason: "含隐私，释放前切除" })}>
                    {s.cut ? "已切除" : "标记并切除"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="muted small">
          已播出（过了观察窗）才发现的片段不能在这里撤回，需到复盘对该片段标记，系统如实记“曾暴露”并立即停后续。
        </p>
      </section>

      <section className="card">
        <h2>迟发现处置（对已播出片段）</h2>
        <div className="row gap">
          <input className="input grow" placeholder="编辑处置说明（解除冻结时必填）" value={note}
            onChange={(e) => setNote(e.target.value)} />
          <button className="btn" disabled={!hl.safety_hold || !note.trim()}
            onClick={() => run("/api/hotline/hold/release", { note: note.trim() }).then(() => setNote(""))}>
            编辑处置完成，解除冻结
          </button>
        </div>
      </section>
    </>
  );
}

function HoldRelease({ run }: { run: Run }) {
  const [note, setNote] = useState("");
  return (
    <div className="row gap" style={{ marginTop: 10 }}>
      <input className="input grow" placeholder="编辑处置说明" value={note}
        onChange={(e) => setNote(e.target.value)} />
      <button className="btn btn-primary" disabled={!note.trim()}
        onClick={() => run("/api/hotline/hold/release", { note: note.trim() }).then(() => setNote(""))}>
        解除冻结
      </button>
    </div>
  );
}

function HostPanel({ hl, run }: { hl: HotlineState; run: Run }) {
  const [text, setText] = useState("");
  return (
    <section className="card">
      <h2>主持席（发言即时上听众支路；返听只含已通过观察的来电，晚 10 秒）</h2>
      <p className="muted small">
        本页看不到来电原路与真实联系方式，无法偷听未观察内容后即时转述。
      </p>
      <div className="row gap">
        <input className="input grow" placeholder="主持本秒发言（即时播出，不受来电切除牵连）" value={text}
          onChange={(e) => setText(e.target.value)} />
        <button className="btn btn-primary" disabled={!text.trim()}
          onClick={() => run("/api/hotline/host-text", { text: text.trim() }).then(() => setText(""))}>
          发言（当前秒）
        </button>
      </div>
      <div className="hl-monitor">
        <div className="mini muted">主持返听（延时 {hl.delay_sec}s）：</div>
        {hl.monitor_path.length === 0 && <div className="empty">暂无可返听的已放行来电。</div>}
        {hl.monitor_path.map((x, i) => (
          <div key={i} className="channel-row host-mon">
            <span className="ch-time">{ss(x.at_sec)}</span>
            <span className="pill ok">来电 {x.call_no}</span>
            <span className="ch-text">{x.text}</span>
          </div>
        ))}
      </div>
    </section>
  );
}

function Timeline({ hl, privileged }: { hl: HotlineState; privileged: boolean }) {
  return (
    <section className="card">
      <h2>三路音路屏幕（一秒文本片段，带来源/通话号/时刻）</h2>
      <div className="hl-channels">
        {privileged && (
          <ChannelColumn title="来电原路（仅接线/安全岗）" items={hl.raw_path.map((r) => ({
            at_sec: r.origin_sec, call_no: r.call_no, origin_sec: r.origin_sec,
            text: r.text, kind: "caller" as const,
          }))} tone="raw" />
        )}
        <ChannelColumn title="主持返听（晚 10 秒、只含放行来电）" items={hl.monitor_path} tone="monitor" />
        <ChannelColumn title="听众实际听到（主持即时 + 放行来电/台号）" items={hl.audience_path} tone="air" />
      </div>
    </section>
  );
}

function ChannelColumn({ title, items, tone }: {
  title: string; items: ChannelItem[]; tone: "raw" | "monitor" | "air";
}) {
  return (
    <div className={`hl-channel ch-${tone}`}>
      <div className="hl-channel-title">{title}</div>
      <div className="hl-channel-body">
        {items.length === 0 && <div className="empty">暂无内容</div>}
        {items.map((x, i) => (
          <div key={i} className={`channel-row kind-${x.kind}`}>
            <span className="ch-time">{ss(x.at_sec)}</span>
            <span className={`pill kind-pill kind-${x.kind}`}>{KIND_CN[x.kind]}</span>
            <span className="ch-call">{x.call_no}</span>
            <span className="ch-text">{x.text}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function ReviewPanel({ review, run, role }: {
  review: AppState["hotline"]["review"]; run: Run; role: string;
}) {
  const dispColor: Record<string, string> = {
    aired: "ok", cut: "danger", exposed: "danger", dropped: "warn", pending: "warn",
  };
  const canSafety = role === "safety";
  return (
    <section className="card">
      <div className="card-head">
        <h2>实际播出复盘（每条原文的精确去向）</h2>
        <div className="tags">
          <span className="pill ok">正常已播 {review.caller_aired}</span>
          <span className="pill danger">切除 {review.caller_cut}</span>
          <span className="pill danger">迟发现暴露 {review.caller_exposed}</span>
          <span className="pill warn">未播 {review.caller_not_played}</span>
          <span className="pill muted">台号填充 {review.filler_played}</span>
        </div>
      </div>
      <div className="rec-numbers">
        <div><span>主持等待合计</span><b>{mmss(review.host_wait_sec)}</b></div>
        <div><span>来电支路延时</span><b>{mmss(review.program_delay_sec)}</b></div>
        <div><span>合法主持内容损失</span><b>{mmss(review.legal_host_content_lost_sec)}</b></div>
        <div><span>来电原文总数</span><b>{review.caller_total}</b></div>
      </div>
      {canSafety && (
        <p className="muted small">
          安全员若在片段已播出后才发现隐私，可在该行点“迟发现标记”：系统如实记“曾暴露”（不伪造撤回），
          立即安全冻结该通话后续，待编辑处置。
        </p>
      )}
      <table className="table compact">
        <thead>
          <tr><th>通话号</th><th>产生秒</th><th>释放/播出秒</th><th>原文</th><th>去向</th>{canSafety && <th>迟发现处置</th>}</tr>
        </thead>
        <tbody>
          {review.items.map((it: ReviewItem) => (
            <tr key={it.segment_id}>
              <td>{it.call_no}</td>
              <td>{ss(it.origin_sec)}</td>
              <td>{it.released_sec === null ? "未播" : ss(it.released_sec)}</td>
              <td className="mono">{it.text}</td>
              <td><span className={`pill ${dispColor[it.disposition] ?? "muted"}`}>{it.disposition_cn}</span></td>
              {canSafety && (
                <td>
                  {it.disposition === "aired" ? (
                    <button className="btn btn-danger"
                      onClick={() => run("/api/hotline/flag", { segment_id: it.segment_id, reason: "播出后才发现含隐私，如实记暴露" })}>
                      迟发现标记（记暴露）
                    </button>
                  ) : (
                    <span className="mini muted">—</span>
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function ActionLog({ hl }: { hl: HotlineState }) {
  return (
    <section className="card">
      <h2>热线操作留痕</h2>
      <div className="feed">
        {[...hl.actions].reverse().map((a) => (
          <div key={a.id} className="feed-item">
            <span className="feed-time">{ss(a.at_sec)}</span>
            <span className="feed-actor">{a.actor_name ?? "系统"}</span>
            <span>{a.message}</span>
          </div>
        ))}
      </div>
    </section>
  );
}
