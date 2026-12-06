import type { AppState } from "./types";

const TOKEN_KEY = "newsroom.token";

export function storedToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function rememberToken(token: string) {
  try {
    localStorage.setItem(TOKEN_KEY, token);
  } catch {
    /* ignore */
  }
}

export function clearToken() {
  try {
    localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* ignore */
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function api<T = any>(
  path: string,
  opts: { method?: string; body?: unknown; token?: string | null } = {},
): Promise<T> {
  const token = opts.token ?? storedToken();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers["X-Token"] = token;
  const res = await fetch(path, {
    method: opts.method ?? "GET",
    headers,
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
  });
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? typeof data.detail === "string"
          ? data.detail
          : JSON.stringify(data.detail)
        : `请求失败 (${res.status})`;
    throw new ApiError(res.status, detail);
  }
  return data as T;
}

export function fetchState(token: string) {
  return api<AppState>("/api/state", { token });
}

export function openStream(
  token: string,
  onState: (s: AppState) => void,
  onError?: (e: Event) => void,
): () => void {
  const url = `/api/stream?token=${encodeURIComponent(token)}`;
  let es: EventSource | null = new EventSource(url);
  let closed = false;

  const attach = (source: EventSource) => {
    source.addEventListener("state", (ev) => {
      try {
        onState(JSON.parse((ev as MessageEvent).data) as AppState);
      } catch {
        /* ignore malformed frame */
      }
    });
    source.onerror = (e) => {
      if (closed) return;
      onError?.(e);
      // Browsers auto-reconnect with the same token in the query string.
      if (source.readyState === EventSource.CLOSED) {
        source.close();
        // retry once after a short delay
        window.setTimeout(() => {
          if (!closed) {
            es = new EventSource(url);
            attach(es);
          }
        }, 1500);
      }
    };
  };
  attach(es);
  return () => {
    closed = true;
    es?.close();
  };
}
