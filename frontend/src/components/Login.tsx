import { useEffect, useState } from "react";
import { api } from "../api";
import type { User } from "../types";

const ROLE_HINT: Record<string, string> = {
  producer: "编排串联单、批准恢复方案、退回稿件",
  reporter: "提交稿件、标记音源就绪、查看退回意见",
  host: "确认提纲、热线发言与延时返听",
  director: "开始/结束播出、暂停时钟、热线时钟与复盘",
  operator: "热线接线：登记来电、确认同意、接入/断开、录来电文本",
  safety: "安全播出：10 秒观察缓冲、释放前切除、离线/恢复、迟发现处置",
};

export default function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [users, setUsers] = useState<User[]>([]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api<{ users: User[] }>("/api/users")
      .then((r) => setUsers(r.users))
      .catch((e) => setErr(e.message));
  }, []);

  return (
    <div className="login card">
      <div className="login-head">
        <h1>广播直播编务协作台</h1>
        <p>午间新闻 12:00 档 · 12:12 整点联播硬点前收口</p>
        <p className="muted">选择演示身份进入。本应用不连接真实电台设备，音源为本地模拟。</p>
      </div>
      {err && <div className="login-error">{err}</div>}
      <div className="login-grid">
        {users.map((u) => (
          <button key={u.id} className={`login-user role-${u.role}`} onClick={() => onLogin(u)}>
            <span className="lu-name">
              {u.name} <em>{u.title}</em>
            </span>
            <span className="lu-hint">{ROLE_HINT[u.role]}</span>
            <span className="lu-id">{u.id}</span>
          </button>
        ))}
        {users.length === 0 && !err && <div className="muted">正在加载演示账号…</div>}
      </div>
      <div className="login-foot muted">
        令牌保存在本机，可随时切换身份；同一时间只有一个节目、一个正式在播段。
      </div>
    </div>
  );
}
