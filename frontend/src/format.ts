export function fmt(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return "--:--";
  const neg = sec < 0;
  const s = Math.round(Math.abs(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return `${neg ? "-" : ""}${pad(h)}:${pad(m)}:${pad(r)}`;
}

export function mmss(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return "--:--";
  const neg = sec < 0;
  const s = Math.round(Math.abs(sec));
  return `${neg ? "-" : ""}${pad(Math.floor(s / 60))}:${pad(s % 60)}`;
}

function pad(n: number) {
  return n.toString().padStart(2, "0");
}

export const STATUS_LABEL: Record<string, string> = {
  planned: "待播",
  airing: "在播",
  aired: "已播",
  withdrawn: "已撤出",
};

export const SCRIPT_LABEL: Record<string, string> = {
  draft: "草稿",
  submitted: "已交稿",
  returned: "已退回",
};

export const OUTLINE_LABEL: Record<string, string> = {
  pending: "提纲待确认",
  confirmed: "提纲已确认",
  needs_reconfirm: "提纲需重新确认",
};

export const EVENT_LABEL: Record<string, string> = {
  program: "节目",
  overrun: "超时",
  clock: "时钟",
  segment_start: "开始播出",
  segment_stop: "结束播出",
  script_submitted: "稿件提交",
  script_returned: "稿件退回",
  late_script: "迟交稿",
  audio_ready: "音源就绪",
  audio_unready: "音源撤销",
  outline_saved: "提纲保存",
  outline_confirmed: "提纲确认",
  compress_approved: "压缩批准",
  withdraw_approved: "撤出批准",
  recovery_approved: "恢复批准",
  reorder: "调整顺序",
  prep_after_withdraw: "撤后消息",
  override_request: "临时处置",
  override_ack: "处置受理",
  note: "备注",
};

export function segClass(status: string): string {
  return `seg seg-${status}`;
}

/** Format a clock value for HTML <input type="time" step="1"> (HH:MM:SS). */
export function toTimeInput(sec: number | undefined | null): string {
  if (sec === null || sec === undefined) return "";
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return `${pad(h)}:${pad(m)}:${pad(r)}`;
}

export function fromTimeInput(v: string): number | null {
  const m = v.match(/^([0-2]?\d):([0-5]\d)(?::([0-5]\d))?$/);
  if (!m) return null;
  return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3] ?? 0);
}

export function clockText(nowSec: number, running: boolean): string {
  return `${fmt(nowSec)}${running ? "" : "（暂停）"}`;
}

export function secondsToInput(sec: number): number {
  return Math.round(sec);
}
