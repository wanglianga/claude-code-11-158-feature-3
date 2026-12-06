import { useEffect, useRef, useState } from "react";
import { api, fetchState, openStream, rememberToken, storedToken, ApiError } from "./api";
import type { AppState, User } from "./types";
import Login from "./components/Login";
import ClockBar from "./components/ClockBar";
import ProducerDesk from "./components/ProducerDesk";
import ReporterDesk from "./components/ReporterDesk";
import HostDesk from "./components/HostDesk";
import DirectorDesk from "./components/DirectorDesk";
import Rundown from "./components/Rundown";
import FactsPanel from "./components/FactsPanel";
import Handover from "./components/Handover";
import HotlineDesk from "./components/HotlineDesk";

type Tab = "rundown" | "producer" | "reporter" | "host" | "director" | "facts" | "handover" | "hotline";

interface Toast {
  id: number;
  kind: "ok" | "err";
  text: string;
}

const ROLE_TABS: Record<string, Tab[]> = {
  producer: ["producer", "hotline", "reporter", "host", "director"],
  reporter: ["reporter"],
  host: ["host", "hotline"],
  director: ["director", "hotline"],
  operator: ["hotline"],
  safety: ["hotline"],
};

const TAB_LABEL: Record<Tab, string> = {
  rundown: "串联单",
  producer: "制片编排",
  reporter: "记者稿件",
  host: "主持提纲",
  director: "导播控制",
  facts: "播出记录",
  handover: "交班待办",
  hotline: "热线安全播出",
};

export default function App() {
  const [state, setState] = useState<AppState | null>(null);
  const [token, setToken] = useState<string | null>(storedToken());
  const [loginError, setLoginError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("rundown");
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [connected, setConnected] = useState(false);
  const toastId = useRef(0);

  function pushToast(kind: "ok" | "err", text: string) {
    const id = ++toastId.current;
    setToasts((t) => [...t, { id, kind, text }]);
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === "err" ? 7000 : 4000);
  }

  // initial fetch + live SSE updates; poll fallback if SSE drops
  useEffect(() => {
    if (!token) {
      setState(null);
      return;
    }
    let cancelled = false;
    setLoginError(null);
    fetchState(token)
      .then((s) => {
        if (cancelled) return;
        setState(s);
        const first = ROLE_TABS[s.user.role];
        setTab(first ? first[0] : "rundown");
      })
      .catch((e: ApiError) => {
        if (cancelled) return;
        if (e.status === 401) {
          setToken(null);
          setLoginError("登录已失效，请重新选择身份");
        } else {
          pushToast("err", e.message);
        }
      });
    const close = openStream(
      token,
      (s) => {
        setConnected(true);
        setState(s);
      },
      () => setConnected(false),
    );
    const poll = window.setInterval(() => {
      if (!connected) {
        fetchState(token).then(setState).catch(() => undefined);
      }
    }, 4000);
    return () => {
      cancelled = true;
      close();
      window.clearInterval(poll);
    };
  }, [token]);

  async function run<T = any>(path: string, body?: unknown, method = "POST"): Promise<T | null> {
    if (!token) return null;
    try {
      const r = await api<T>(path, { method, body });
      if (body !== undefined || method !== "GET") {
        const s = await fetchState(token);
        setState(s);
      }
      return r;
    } catch (e) {
      const err = e as ApiError;
      pushToast("err", err.message);
      return null;
    }
  }

  async function login(user: User) {
    rememberToken(user.token);
    setToken(user.token);
  }

  function logout() {
    setToken(null);
    setState(null);
    setConnected(false);
    try {
      localStorage.removeItem("newsroom.token");
    } catch {
      /* ignore */
    }
  }

  if (!state) {
    return (
      <div className="app login-wrap">
        {loginError && <div className="login-error">{loginError}</div>}
        <Login onLogin={login} />
      </div>
    );
  }

  const tabs: Tab[] = ["rundown", ...(ROLE_TABS[state.user.role] ?? []), "facts", "handover"];

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          <div>
            <div className="brand-title">{state.program.title}</div>
            <div className="brand-sub">{state.program.subtitle}</div>
          </div>
        </div>
        <ClockBar state={state} />
        <div className="who">
          <div className="who-name">{state.user.name}</div>
          <div className="who-role">{state.role_label}</div>
          <button className="btn btn-ghost" onClick={logout}>
            切换身份
          </button>
        </div>
      </header>

      <div className="statusline">
        <span className={`live-dot ${state.current ? "on" : ""}`} />
        {state.current ? (
          <span>
            正在播出：<b>{state.current.id} {state.current.title}</b> · 已播 {fmtDur(state.elapsed_live_sec)} ·
            实际开始 {fmtClock(state.current.actual_start_sec)}
          </span>
        ) : (
          <span>当前无在播段{state.program.clock_running ? "，节目时钟在走" : "，节目时钟已暂停"}</span>
        )}
        <span className={`conn ${connected ? "on" : ""}`}>{connected ? "实时同步中" : "轮询同步中"}</span>
      </div>

      <nav className="tabs">
        {tabs.map((t) => (
          <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>
            {TAB_LABEL[t]}
            {t === "handover" && openTodos(state) > 0 && <span className="badge">{openTodos(state)}</span>}
            {t === "director" && state.recovery.unrecoverable && <span className="badge warn">!</span>}
          </button>
        ))}
      </nav>

      <main className="content">
        {tab === "rundown" && <Rundown state={state} />}
        {tab === "producer" && <ProducerDesk state={state} run={run} />}
        {tab === "reporter" && <ReporterDesk state={state} run={run} />}
        {tab === "host" && <HostDesk state={state} run={run} />}
        {tab === "director" && <DirectorDesk state={state} run={run} />}
        {tab === "hotline" && <HotlineDesk state={state} run={run} />}
        {tab === "facts" && <FactsPanel state={state} />}
        {tab === "handover" && <Handover state={state} run={run} />}
      </main>

      <div className="toasts">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>
            {t.text}
          </div>
        ))}
      </div>
    </div>
  );
}

function openTodos(s: AppState) {
  return s.todos.filter((t) => t.status === "open").length;
}

function fmtDur(sec: number | null) {
  if (sec === null) return "--:--";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${s.toString().padStart(2, "0")}`;
}

function fmtClock(sec: number | null | undefined) {
  if (sec === null || sec === undefined) return "--:--";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  const p = (n: number) => n.toString().padStart(2, "0");
  return `${p(h)}:${p(m)}:${p(s)}`;
}
