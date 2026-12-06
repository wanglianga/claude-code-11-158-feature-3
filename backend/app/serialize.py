"""Shared serialization and domain helpers."""

from __future__ import annotations

import json

from .db import PROGRAM_ID, add_todo, bump_version, connect, log_event, write_tx
from .recovery import fmt_mmss


def load_segment(row) -> dict:
    d = dict(row)
    try:
        d["outline_points"] = json.loads(d.pop("outline_points") or "[]")
    except ValueError:
        d["outline_points"] = []
    try:
        d["outline_diff"] = json.loads(d.pop("outline_diff") or "[]")
    except ValueError:
        d["outline_diff"] = []
    return d


def load_segments(conn, program_id: str = PROGRAM_ID) -> list[dict]:
    return [load_segment(r) for r in conn.execute(
        "SELECT * FROM segments WHERE program_id=? ORDER BY seq", (program_id,)
    )]


def readiness(seg: dict) -> dict:
    reasons: list[dict] = []
    if seg["status"] in ("aired", "withdrawn"):
        return {"ready": False, "blocked": True, "reasons": [
            {"code": "status", "message": "该段已结束，不能再开始"}
        ]}
    if seg["status"] == "airing":
        return {"ready": False, "blocked": True, "reasons": [
            {"code": "status", "message": "该段正在播出"}
        ]}
    if seg["script_status"] != "submitted":
        reasons.append({"code": "script", "message": "稿件未提交",
                        "detail": "记者尚未交稿" if seg["script_status"] == "draft" else "稿件已被退回，需重新提交"})
    if not seg["audio_ready"]:
        reasons.append({"code": "audio", "message": "音源未就绪",
                        "detail": "本地音源尚未标记就绪"})
    if seg["outline_status"] != "confirmed":
        reasons.append({"code": "outline",
                        "message": "主持提纲未确认，需重新确认" if seg["outline_status"] == "needs_reconfirm"
                                   else "主持提纲未确认",
                        "detail": "提纲待确认" if seg["outline_status"] == "pending" else "提纲因压缩需要重新确认"})
    return {"ready": not reasons, "blocked": bool(reasons), "reasons": reasons}


def segment_view(seg: dict, now: float) -> dict:
    view = dict(seg)
    view.pop("program_id", None)
    rd = readiness(seg)
    view["readiness"] = rd
    view["outline_duration_sec"] = sum(int(p.get("sec", 0)) for p in seg["outline_points"])
    return view


PLANNED = ("planned",)


def planned_segments(conn) -> list[dict]:
    return [load_segment(r) for r in conn.execute(
        "SELECT * FROM segments WHERE program_id=? AND status='planned' ORDER BY seq",
        (PROGRAM_ID,)
    )]


def current_airing(conn):
    row = conn.execute(
        "SELECT * FROM segments WHERE program_id=? AND status='airing'", (PROGRAM_ID,)
    ).fetchone()
    return load_segment(row) if row else None


def schedule_rows(planned: list[dict], now: float) -> list[dict]:
    """Projected plan for remaining planned rows starting at the current clock."""
    t = float(now)
    out = []
    for seg in planned:
        dur = int(seg["duration_sec"])
        out.append({**seg, "plan_start_sec": t,
                    "plan_end_sec": t + dur,
                    "readiness": readiness(seg)})
        t += dur
    return out


def derive_todos(conn, now: float, actor: dict | None, seg_ids: list[str] | None = None):
    """Auto-create handover todos for newly relevant preparation problems."""
    planned = planned_segments(conn)
    existing = {r["segment_id"] for r in conn.execute(
        "SELECT segment_id FROM todos WHERE status='open' AND auto=1"
    )}
    for seg in planned:
        if seg_ids and seg["id"] not in seg_ids:
            continue
        rd = readiness(seg)
        if rd["ready"] or seg["id"] in existing:
            continue
        label = "、".join(r["message"] for r in rd["reasons"])
        add_todo(conn, now, f"{seg['id']}「{seg['title']}」{label}，需在开播前处理",
                 seg["id"], actor["id"] if actor else None, auto=True)
        existing.add(seg["id"])


def add_fact_ready(conn, now: float):
    """Keep the auto clock/plan sync lightweight; version bump lives in endpoints."""
    pass


def require_hardpoint_ok(total_sec: int, remaining_sec: int) -> tuple[bool, str]:
    return total_sec <= remaining_sec, (
        f"剩余内容 {fmt_mmss(total_sec)} 已超过距硬点剩余 {fmt_mmss(remaining_sec)}"
        if total_sec > remaining_sec else ""
    )


def transactional(fn):
    """Run fn(conn, ...) inside BEGIN IMMEDIATE on its own connection."""

    def wrapper(*args, **kwargs):
        conn = connect()
        try:
            with write_tx(conn):
                return fn(conn, *args, **kwargs)
        finally:
            conn.close()
    return wrapper
