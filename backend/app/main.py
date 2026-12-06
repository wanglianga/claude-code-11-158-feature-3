"""FastAPI entrypoint for the broadcast newsroom desk."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .db import (
    HARD_POINT_SEC, PROGRAM_ID, add_todo, bump_version, clock_now, connect, init_db,
    log_event, set_clock, write_tx,
)
from . import hotline
from .models import (
    ApproveIn, AudioIn, CallerTextIn, CallIdIn, CallRegisterIn, ClockAdvanceIn, ClockPauseIn,
    ConsentIn, DisconnectIn, FlagIn, HoldReleaseIn, HostTextIn, HotlineAdvanceIn, ManualPlanIn,
    OutlineIn, OverrideIn, ReorderIn, ReturnIn, SafetyResumeIn, ScriptIn, StartIn, StopIn, TodoIn,
    current_user, require, ROLE_LABEL,
)
from .recovery import build_recovery, compress_points, fmt, fmt_mmss, points_of
from .serialize import (
    current_airing, load_segments, planned_segments, readiness, schedule_rows,
    segment_view,
)


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db()
        yield

    app = FastAPI(
        title="广播直播编务协作台",
        description="串联单、稿件、提纲、导播播出与硬点恢复建议。",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_headers=["*"],
        allow_methods=["*"],
    )

    # ---------------------------------------------------------------- helpers
    def program_state(conn) -> dict:
        now, running = clock_now(conn)
        p = dict(conn.execute("SELECT * FROM programs WHERE id=?", (PROGRAM_ID,)).fetchone())
        p["now_sec"] = now
        p["remaining_sec"] = max(0, p["hardpoint_sec"] - now)
        p["clock_running"] = running
        return p

    def plan_anchor(conn) -> float:
        now, _ = clock_now(conn)
        current = current_airing(conn)
        if current:
            f = conn.execute(
                "SELECT actual_start_sec FROM facts WHERE segment_id=? AND actual_end_sec IS NULL",
                (current["id"],)).fetchone()
            if f and f["actual_start_sec"] is not None:
                return max(now, float(f["actual_start_sec"]) + float(current["duration_sec"]))
        return now

    def recovery_view(conn) -> dict:
        p = dict(conn.execute(
            "SELECT hardpoint_sec FROM programs WHERE id=?", (PROGRAM_ID,)).fetchone())
        planned = planned_segments(conn)
        return build_recovery(planned, int(plan_anchor(conn)), int(p["hardpoint_sec"]), 0)

    def list_events(conn, limit: int = 80) -> list[dict]:
        rows = conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            try:
                d["detail"] = json.loads(d.pop("detail_json") or "null")
            except ValueError:
                d["detail"] = None
            out.append(d)
        return out

    def list_facts(conn) -> list[dict]:
        rows = conn.execute(
            "SELECT f.*, s.title AS title, s.kind AS kind, s.seq AS seq,"
            " u.name AS owner_name, s.host_id AS host_id"
            " FROM facts f JOIN segments s ON s.id=f.segment_id"
            " LEFT JOIN users u ON u.id=s.owner_id"
            " ORDER BY f.id"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_todos(conn) -> list[dict]:
        rows = conn.execute(
            "SELECT t.*, s.title AS segment_title, u.name AS creator_name"
            " FROM todos t LEFT JOIN segments s ON s.id=t.segment_id"
            " LEFT JOIN users u ON u.id=t.created_by ORDER BY t.status, t.id"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_approvals(conn) -> list[dict]:
        out = []
        for r in conn.execute("SELECT * FROM approvals ORDER BY id DESC").fetchall():
            d = dict(r)
            d["summary"] = json.loads(d.pop("summary_json") or "{}")
            d["items"] = json.loads(d.pop("items_json") or "[]")
            out.append(d)
        return out

    def state_payload(conn, user) -> dict:
        # 热线时钟走动时按真实时间懒推进，落定到期观察窗；暂停/无新秒时为只读，不开写事务。
        # 网页刷新/重启不影响服务端时间（基准在库内）。
        hotline.sync_clock(conn)
        p = program_state(conn)
        segments = load_segments(conn)
        current = current_airing(conn)
        cur_start = None
        if current:
            f = conn.execute(
                "SELECT actual_start_sec, plan_start_sec, plan_end_sec FROM facts"
                " WHERE segment_id=? AND actual_end_sec IS NULL", (current["id"],)
            ).fetchone()
            if f:
                cur_start = f["actual_start_sec"]
                current = {**current, "actual_start_sec": f["actual_start_sec"],
                           "plan_start_sec": f["plan_start_sec"],
                           "plan_end_sec": f["plan_end_sec"]}
        # Remaining planned rows start once the on-air segment is projected to finish,
        # never before the current clock, so projections don't overlap the live segment.
        anchor = float(p["now_sec"])
        if current and cur_start is not None:
            anchor = max(anchor, float(cur_start) + float(current["duration_sec"]))
        planned = [s for s in segments if s["status"] == "planned"]
        sched = schedule_rows(planned, anchor)
        by_id = {s["id"]: s for s in sched}
        for s in segments:
            if s["id"] in by_id:
                s["plan_start_sec"] = by_id[s["id"]]["plan_start_sec"]
                s["plan_end_sec"] = by_id[s["id"]]["plan_end_sec"]
        nxt = ({**segment_view(planned[0], p["now_sec"]),
                "plan_start_sec": by_id[planned[0]["id"]]["plan_start_sec"],
                "plan_end_sec": by_id[planned[0]["id"]]["plan_end_sec"]}
               if planned else None)
        rec = build_recovery(planned, int(anchor), int(p["hardpoint_sec"]),
                             sum(int(s["min_sec"]) for s in planned if s["must_play"]))
        p["plan_anchor_sec"] = anchor
        return {
            "program": p,
            "user": user,
            "role_label": ROLE_LABEL.get(user["role"], user["role"]),
            "segments": [segment_view(s, p["now_sec"]) for s in segments],
            "schedule": [
                {**segment_view(s, p["now_sec"]),
                 "plan_start_sec": x["plan_start_sec"], "plan_end_sec": x["plan_end_sec"]}
                for s, x in zip(planned, sched)
            ],
            "current": current,
            "next": nxt,
            "facts": list_facts(conn),
            "events": list_events(conn),
            "todos": list_todos(conn),
            "approvals": list_approvals(conn),
            "recovery": rec,
            "elapsed_live_sec": (p["now_sec"] - cur_start) if cur_start else None,
            "hotline": hotline.hotline_state(conn, user),
        }

    def refresh_auto_todos(conn, now: float, actor):
        """Mark auto todos done once their segment is ready or no longer schedulable."""
        rows = conn.execute(
            "SELECT * FROM todos WHERE auto=1 AND status='open' AND segment_id IS NOT NULL"
        ).fetchall()
        for t in rows:
            seg_row = conn.execute("SELECT * FROM segments WHERE id=?", (t["segment_id"],)).fetchone()
            if not seg_row:
                continue
            seg = dict(seg_row)
            if seg["status"] != "planned" or readiness(seg)["ready"]:
                conn.execute("UPDATE todos SET status='done' WHERE id=?", (t["id"],))

    def guard_plan_total(conn, total_sec: int, expected: int | None = None) -> int:
        remaining = int(HARD_POINT_SEC - plan_anchor(conn))
        if expected is not None and total_sec != expected:
            raise HTTPException(409, f"组合合计 {fmt(total_sec)} 与距硬点剩余 {fmt(remaining)} 不一致，"
                                     "不能声称准点；请调整时长或撤段组合。")
        if total_sec > remaining:
            raise HTTPException(
                409,
                f"组合合计 {fmt(total_sec)} 超过距硬点剩余 {fmt(remaining)}，不是合法恢复方案。",
            )
        if total_sec < remaining:
            raise HTTPException(
                409,
                f"组合合计 {fmt(total_sec)} 少于距硬点剩余 {fmt(remaining)}，会在硬点前留下空档，"
                "不能用静音或缩时长假装准点。",
            )
        return remaining

    def require_recoverable(conn):
        rec = recovery_view(conn)
        if rec["unrecoverable"]:
            raise HTTPException(409, rec["unrecoverable_reason"])
        return rec

    # ---------------------------------------------------------------- auth/state
    @app.get("/api/me")
    def me(user=Depends(current_user)):
        return {"user": user, "role_label": ROLE_LABEL.get(user["role"], user["role"])}

    @app.get("/api/users")
    def users():
        c = connect()
        try:
            return {"users": [dict(r) for r in c.execute(
                "SELECT id,name,role,title,token FROM users ORDER BY role, id")]}
        finally:
            c.close()

    @app.get("/api/bootstrap")
    def bootstrap(user=Depends(current_user)):
        c = connect()
        try:
            return state_payload(c, user)
        finally:
            c.close()

    @app.get("/api/state")
    def state(user=Depends(current_user)):
        c = connect()
        try:
            return state_payload(c, user)
        finally:
            c.close()

    @app.get("/api/stream")
    def stream(request: Request, user=Depends(current_user)):
        import time as _time

        def gen():
            last = None
            last_beat = 0.0
            while True:
                if request.is_disconnected():
                    break
                c = connect()
                try:
                    payload = state_payload(c, user)
                finally:
                    c.close()
                body = json.dumps(payload, ensure_ascii=False)
                stamp = _time.monotonic()
                if body != last:
                    yield f"event: state\ndata: {body}\n\n"
                    last = body
                    last_beat = stamp
                elif stamp - last_beat > 15:
                    # keep intermediaries from timing out an idle stream
                    yield ": keepalive\n\n"
                    last_beat = stamp
                _time.sleep(1.0)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    # ---------------------------------------------------------------- scripts
    @app.post("/api/segments/{sid}/script")
    def submit_script(sid: str, body: ScriptIn, user=Depends(require("reporter"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                seg = c.execute("SELECT * FROM segments WHERE id=?", (sid,)).fetchone()
                if not seg:
                    raise HTTPException(404, "内容不存在")
                if seg["owner_id"] != user["id"]:
                    raise HTTPException(403, f"该稿件由 {seg['owner_id']} 负责，不能越权提交")
                seg = dict(seg)
                lateness = now > (seg["baseline_start_sec"] or 0) and seg["status"] in ("airing", "aired")
                c.execute(
                    "INSERT INTO script_versions (segment_id,version,author_id,content,"
                    "submitted_at_sec,late,note) VALUES (?,?,?,?,?,?,?)",
                    (sid, seg["script_version"] + 1, user["id"], body.content, now,
                     1 if lateness else 0, body.note),
                )
                if seg["status"] == "withdrawn":
                    c.execute(
                        "UPDATE segments SET script_status='submitted', script_text=?,"
                        " script_version=script_version+1, script_submitted_sec=? WHERE id=?",
                        (body.content, now, sid),
                    )
                    log_event(c, now, user, "prep_after_withdraw",
                              f"撤段后仍收到「{seg['title']}」稿件 v{seg['script_version'] + 1}，"
                              "已记录归档，不改变播出安排", sid)
                    add_todo(c, now, f"「{seg['title']}」已撤，仍收到迟交稿件，归档并告知记者",
                             sid, "prod-1")
                elif seg["status"] == "airing":
                    c.execute(
                        "UPDATE segments SET script_status='submitted', script_text=?,"
                        " script_version=script_version+1, script_submitted_sec=?, script_late=1"
                        " WHERE id=?",
                        (body.content, now, sid),
                    )
                    log_event(c, now, user, "late_script",
                              f"「{seg['title']}」正在播出时收到新稿件 v{seg['script_version'] + 1}，"
                              "本段已被采用的开播稿件快照保持不变", sid)
                    add_todo(c, now, f"「{seg['title']}」开播后收到迟交稿，核对哪些内容可口头补充",
                             sid, "prod-1")
                elif seg["status"] == "aired":
                    c.execute(
                        "UPDATE segments SET script_status='submitted', script_text=?,"
                        " script_version=script_version+1, script_submitted_sec=?, script_late=1"
                        " WHERE id=?", (body.content, now, sid),
                    )
                    log_event(c, now, user, "late_script",
                              f"「{seg['title']}」播出结束后才收到 v{seg['script_version'] + 1} 稿件，"
                              "只归档，不改写已发生事实", sid)
                else:
                    c.execute(
                        "UPDATE segments SET script_status='submitted', script_text=?,"
                        " script_version=script_version+1, script_submitted_sec=? WHERE id=?",
                        (body.content, now, sid),
                    )
                    log_event(c, now, user, "script_submitted",
                              f"记者提交「{seg['title']}」稿件 v{seg['script_version'] + 1}", sid)
                    refresh_auto_todos(c, now, user)
                bump_version(c)
                return {"ok": True, "now_sec": now}
        finally:
            c.close()

    @app.post("/api/segments/{sid}/script/return")
    def return_script(sid: str, body: ReturnIn, user=Depends(require("producer"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                seg = dict(c.execute("SELECT * FROM segments WHERE id=?", (sid,)).fetchone() or {})
                if not seg:
                    raise HTTPException(404, "内容不存在")
                if seg["status"] in ("airing", "aired"):
                    raise HTTPException(409, "已开播/已播段的稿件只可归档，不能退回改写")
                if seg["script_status"] not in ("submitted", "returned"):
                    raise HTTPException(409, "尚未交稿，无需退回")
                c.execute(
                    "UPDATE segments SET script_status='returned', note=? WHERE id=?",
                    (body.note, sid),
                )
                log_event(c, now, user, "script_returned",
                          f"制片人退回「{seg['title']}」稿件：{body.note}", sid)
                add_todo(c, now, f"「{seg['title']}」稿件被退回，记者需按意见重交", sid, "rep-1")
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/segments/{sid}/audio")
    def set_audio(sid: str, body: AudioIn, user=Depends(require("reporter", "producer"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                seg = dict(c.execute("SELECT * FROM segments WHERE id=?", (sid,)).fetchone() or {})
                if not seg:
                    raise HTTPException(404, "内容不存在")
                if seg["status"] in ("airing", "aired"):
                    raise HTTPException(409, "已开播/已播段的音源状态不能回写")
                c.execute("UPDATE segments SET audio_ready=? WHERE id=?",
                          (1 if body.ready else 0, sid))
                if seg["status"] == "withdrawn":
                    log_event(c, now, user, "prep_after_withdraw",
                              f"撤段后仍收到「{seg['title']}」音源状态消息，已记录，不改变播出安排", sid)
                else:
                    log_event(c, now, user, "audio_ready" if body.ready else "audio_unready",
                              f"「{seg['title']}」本地音源{('就绪' if body.ready else '撤销就绪')}", sid)
                    refresh_auto_todos(c, now, user)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    # ---------------------------------------------------------------- outline
    @app.post("/api/segments/{sid}/outline")
    def save_outline(sid: str, body: OutlineIn, user=Depends(require("host"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                seg = dict(c.execute("SELECT * FROM segments WHERE id=?", (sid,)).fetchone() or {})
                if not seg:
                    raise HTTPException(404, "内容不存在")
                if seg["status"] in ("airing", "aired"):
                    raise HTTPException(409, "开播后主持提纲不可再修改")
                pts = [p.model_dump() for p in body.points]
                total = sum(p["sec"] for p in pts)
                c.execute(
                    "UPDATE segments SET outline_text=?, outline_points=?, outline_status=?,"
                    " outline_version=outline_version+1, outline_note=?, outline_last_changed_by=?"
                    " WHERE id=?",
                    (body.text, json.dumps(pts, ensure_ascii=False),
                     "needs_reconfirm" if seg["outline_status"] == "confirmed" else seg["outline_status"],
                     f"主持保存提纲，时长 {fmt_mmss(total)}", user["id"], sid),
                )
                c.execute("UPDATE segments SET outline_first_sec=COALESCE(outline_first_sec, ?) WHERE id=?",
                          (now, sid))
                log_event(c, now, user, "outline_saved",
                          f"主持人保存「{seg['title']}」提纲，共 {len(pts)} 处，合计 {fmt_mmss(total)}", sid)
                bump_version(c)
                return {"ok": True, "outline_total_sec": total, "status": "saved"}
        finally:
            c.close()

    @app.post("/api/segments/{sid}/outline/confirm")
    def confirm_outline(sid: str, body: OutlineIn, user=Depends(require("host"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                seg = dict(c.execute("SELECT * FROM segments WHERE id=?", (sid,)).fetchone() or {})
                if not seg:
                    raise HTTPException(404, "内容不存在")
                if seg["status"] in ("airing", "aired"):
                    raise HTTPException(409, "开播后主持提纲不可再修改")
                pts = [p.model_dump() for p in body.points]
                total = sum(p["sec"] for p in pts)
                if total != int(seg["duration_sec"]):
                    raise HTTPException(
                        409,
                        f"提纲合计 {fmt_mmss(total)} 与当前节目时长 {fmt_mmss(seg['duration_sec'])} 不一致，"
                        "压缩后需同步改写提纲再确认。",
                    )
                c.execute(
                    "UPDATE segments SET outline_text=?, outline_points=?, outline_status='confirmed',"
                    " outline_diff='[]', outline_version=outline_version+1, outline_note=?,"
                    " outline_confirmed_by=?, outline_last_changed_by=?"
                    " WHERE id=?",
                    (body.text, json.dumps(pts, ensure_ascii=False),
                     f"主持人确认 {len(pts)} 处提纲，合计 {fmt_mmss(total)}",
                     user["id"], user["id"], sid),
                )
                log_event(c, now, user, "outline_confirmed",
                          f"主持人确认「{seg['title']}」提纲，{len(pts)} 处，合计 {fmt_mmss(total)}", sid)
                refresh_auto_todos(c, now, user)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    # ---------------------------------------------------------------- plan/reorder
    @app.post("/api/plan/reorder")
    def reorder(body: ReorderIn, user=Depends(require("producer"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                planned = planned_segments(c)
                ids = [s["id"] for s in planned]
                if sorted(ids) != sorted(body.ordered_ids):
                    raise HTTPException(409, "只能调整尚未播出的计划段，且不得遗漏或加入段")
                seqs = [s["seq"] for s in planned]
                # park the affected rows on temporary negative seqs first so the
                # UNIQUE(program_id, seq) constraint never trips mid-way.
                for i, seg in enumerate(planned):
                    c.execute("UPDATE segments SET seq=? WHERE id=?", (-1 - i, seg["id"]))
                for pos, sid in enumerate(body.ordered_ids):
                    c.execute("UPDATE segments SET seq=? WHERE id=?", (seqs[pos], sid))
                airing = current_airing(c)
                log_event(c, now, user, "reorder",
                          f"制片人调整剩余顺序：{' → '.join(body.ordered_ids)}"
                          + (f"（在播段 {airing['id']} 保持不动）" if airing else ""))
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    # ---------------------------------------------------------------- clock
    @app.post("/api/clock/pause")
    def pause_clock(body: ClockPauseIn, user=Depends(require("director"))):
        c = connect()
        try:
            with write_tx(c):
                now = clock_now(c)[0]
                set_clock(c, now, False)
                log_event(c, now, user, "clock", f"导播暂停节目时钟于 {fmt(now)}" +
                          (f"：{body.note}" if body.note else ""))
                bump_version(c)
                return {"ok": True, "now_sec": now, "clock_running": False}
        finally:
            c.close()

    @app.post("/api/clock/resume")
    def resume_clock(body: ClockPauseIn, user=Depends(require("director"))):
        c = connect()
        try:
            with write_tx(c):
                now = clock_now(c)[0]
                set_clock(c, now, True)
                log_event(c, now, user, "clock", f"导播恢复节目时钟于 {fmt(now)}")
                bump_version(c)
                return {"ok": True, "now_sec": now, "clock_running": True}
        finally:
            c.close()

    @app.post("/api/clock/advance")
    def advance_clock(body: ClockAdvanceIn, user=Depends(require("director"))):
        """Demo helper: move a paused program clock forward to rehearse a late show.

        Only allowed while no segment is airing and while the clock is paused,
        so it can never fabricate a fake on-air actual or rewrite past facts.
        """
        c = connect()
        try:
            with write_tx(c):
                now, running = clock_now(c)
                if running:
                    raise HTTPException(409, "请先暂停时钟后再推进演示时间")
                if current_airing(c):
                    raise HTTPException(409, "有在播段时不能改写节目时钟")
                if HARD_POINT_SEC - (now + body.seconds) < 0:
                    raise HTTPException(409, "推进后已越过 12:12 硬点，演示时钟不越过硬点")
                set_clock(c, now + body.seconds, False)
                log_event(c, now + body.seconds, user, "clock",
                          f"演示：导播将已暂停的节目时钟推进 {fmt_mmss(body.seconds)}"
                          f"至 {fmt(now + body.seconds)}" + (f"，{body.note}" if body.note else ""))
                bump_version(c)
                return {"ok": True, "now_sec": now + body.seconds}
        finally:
            c.close()

    # ---------------------------------------------------------------- director
    @app.post("/api/director/start")
    def director_start(body: StartIn, user=Depends(require("director"))):
        c = connect()
        try:
            with write_tx(c):
                now, running = clock_now(c)
                airing = c.execute(
                    "SELECT * FROM segments WHERE program_id=? AND status='airing'",
                    (PROGRAM_ID,)).fetchone()
                if airing:
                    raise HTTPException(
                        409,
                        f"已有在播段「{airing['title']}」（{airing['id']}），任意时刻只能有一个正式在播段",
                    )
                planned = planned_segments(c)
                if not planned or planned[0]["id"] != body.segment_id:
                    nxt = planned[0]["id"] if planned else "无"
                    raise HTTPException(409, f"只能开始下一条计划段 {nxt}，不能跳过或重排正在播内容")
                seg = planned[0]
                rd = readiness(seg)
                if not rd["ready"]:
                    detail = "；".join(r["message"] for r in rd["reasons"])
                    raise HTTPException(409, f"「{seg['title']}」尚不具备开播条件：{detail}")
                sched = schedule_rows(planned, now)
                this = sched[0]
                c.execute(
                    "INSERT INTO facts (segment_id,plan_start_sec,plan_end_sec,actual_start_sec,"
                    "script_snapshot,script_version,outline_snapshot,outline_version,started_by)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (seg["id"], this["plan_start_sec"], this["plan_end_sec"], now,
                     seg["script_text"], seg["script_version"], seg["outline_text"],
                     seg["outline_version"], user["id"]),
                )
                c.execute("UPDATE segments SET status='airing' WHERE id=?", (seg["id"],))
                if not running:
                    set_clock(c, now, True)
                    log_event(c, now, user, "clock",
                              f"开始播出「{seg['title']}」，节目时钟自 {fmt(now)} 恢复走动")
                log_event(c, now, user, "segment_start",
                          f"导播 {user['name']} 开始「{seg['title']}」（{seg['id']}），"
                          f"计划 {fmt(this['plan_start_sec'])}–{fmt(this['plan_end_sec'])}，"
                          f"稿件 v{seg['script_version']} 快照已保存", seg["id"])
                bump_version(c)
                return {"ok": True, "now_sec": now, "segment_id": seg["id"]}
        finally:
            c.close()

    @app.post("/api/director/stop")
    def director_stop(body: StopIn, user=Depends(require("director"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                row = c.execute(
                    "SELECT * FROM segments WHERE program_id=? AND status='airing'",
                    (PROGRAM_ID,)).fetchone()
                if not row:
                    raise HTTPException(409, "当前没有在播段")
                seg = dict(row)
                fact = c.execute(
                    "SELECT * FROM facts WHERE segment_id=? AND actual_end_sec IS NULL ORDER BY id DESC",
                    (seg["id"],)).fetchone() or c.execute(
                    "SELECT * FROM facts WHERE segment_id=? ORDER BY id DESC", (seg["id"],)).fetchone()
                if not fact:
                    raise HTTPException(409, "在播段缺少开始事实，状态异常")
                dur = now - fact["actual_start_sec"]
                planned_dur = fact["plan_end_sec"] - fact["plan_start_sec"]
                over = dur - planned_dur
                c.execute(
                    "UPDATE facts SET actual_end_sec=?, stopped_by=?, note=? WHERE id=?",
                    (now, user["id"], body.note, fact["id"]),
                )
                c.execute("UPDATE segments SET status='aired' WHERE id=?", (seg["id"],))
                log_event(c, now, user, "segment_stop",
                          f"导播 {user['name']} 结束「{seg['title']}」，实际 {fmt_mmss(dur)}"
                          f"（计划 {fmt_mmss(planned_dur)}，"
                          + (f"多播 {fmt_mmss(over)}" if over > 0 else f"少播 {fmt_mmss(-over)}")
                          + "）", seg["id"])
                if over > 0:
                    log_event(c, now, user, "overrun",
                              f"「{seg['title']}」超时 {fmt_mmss(over)}，"
                              f"距 12:12 硬点剩余 {fmt_mmss(HARD_POINT_SEC - now)}，请查看恢复建议", seg["id"])
                    p = build_recovery(planned_segments(c), int(now), int(HARD_POINT_SEC), 0)
                    if p["gap_sec"] > 0:
                        add_todo(c, now, f"「{seg['title']}」拖时 {fmt_mmss(over)}，剩余计划差 "
                                 f"{fmt_mmss(p['gap_sec'])}，需制片人批准恢复方案", seg["id"], "prod-1")
                bump_version(c)
                return {"ok": True, "now_sec": now, "actual_sec": dur, "overrun_sec": max(0, over)}
        finally:
            c.close()

    # ---------------------------------------------------------------- grants / override
    @app.post("/api/override/request")
    def request_override(body: OverrideIn, user=Depends(require("director"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                rec = recovery_view(c)
                if not rec["unrecoverable"]:
                    raise HTTPException(409, "当前仍有合法恢复方案，只有无法恢复时才能申请临时处置")
                c.execute(
                    "UPDATE programs SET override_requested=1, override_reason=?, override_by=?,"
                    " override_at_sec=? WHERE id=?",
                    (body.reason, user["name"], now, PROGRAM_ID),
                )
                log_event(c, now, user, "override_request",
                          f"导播申请临时处置：剩余必播最短 {fmt_mmss(rec['must_min_sec'])}"
                          f" 超过剩余 {fmt_mmss(rec['remaining_sec'])}；理由：{body.reason}")
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/override/ack")
    def ack_override(user=Depends(require("producer"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                p = dict(c.execute("SELECT * FROM programs WHERE id=?", (PROGRAM_ID,)).fetchone())
                if not p["override_requested"]:
                    raise HTTPException(409, "没有待处理的临时处置申请")
                c.execute(
                    "INSERT INTO approvals (mode,approved_by,at_sec,available_sec,summary_json,items_json,note)"
                    " VALUES (?,?,?,?,?,?,?)",
                    ("override", user["id"], now, int(p["hardpoint_sec"] - now),
                     json.dumps({"reason": p["override_reason"], "by": p["override_by"]}, ensure_ascii=False),
                     "[]", "制片人已受理临时处置申请"),
                )
                c.execute(
                    "UPDATE programs SET override_requested=0 WHERE id=?", (PROGRAM_ID,))
                log_event(c, now, user, "override_ack",
                          f"制片人受理临时处置申请（申请人 {p['override_by']}）：{p['override_reason']}")
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    # ---------------------------------------------------------------- recovery approve
    def apply_compress(c, rec, now, user, note):
        if rec["gap_sec"] <= 0:
            raise HTTPException(409, "当前计划合计已落在截止内，无需恢复方案；若只是调整顺序请用编排功能")
        proposal = rec["proposal"]
        if not proposal["feasible"]:
            raise HTTPException(409, proposal["reason"] or "压缩方案不可行")
        planned = planned_segments(c)
        items = {it["id"]: it for it in proposal["items"]}
        changed = []
        for seg in planned:
            it = items.get(seg["id"])
            if not it or it["cut_sec"] <= 0:
                continue
            new_pts, _changes, _leftover = compress_points(points_of(seg), it["to_sec"])
            c.execute(
                "UPDATE segments SET duration_sec=?, outline_status=?, outline_points=?,"
                " outline_diff=?, outline_note=? WHERE id=?",
                (it["to_sec"], "needs_reconfirm",
                 json.dumps(new_pts, ensure_ascii=False),
                 json.dumps(it["changes"], ensure_ascii=False),
                 f"制片人批准压缩 {fmt_mmss(it['from_sec'])}→{fmt_mmss(it['to_sec'])}，"
                 f"提纲 {it['outline_change_count']} 处需主持重新确认",
                 seg["id"]),
            )
            changed.append({**it, "title": seg["title"]})
            log_event(c, now, user, "compress_approved",
                      f"「{seg['title']}」计划 {fmt_mmss(it['from_sec'])}→{fmt_mmss(it['to_sec'])}，"
                      f"提纲需改 {it['outline_change_count']} 处", seg["id"],
                      json.dumps(it["changes"], ensure_ascii=False))
            add_todo(c, now, f"「{seg['title']}」压缩后需重新确认提纲（{it['outline_change_count']} 处）",
                     seg["id"], "host-1")
        total_after = proposal["total_after_sec"]
        c.execute(
            "INSERT INTO approvals (mode,approved_by,at_sec,available_sec,summary_json,items_json,note)"
            " VALUES (?,?,?,?,?,?,?)",
            ("compress", user["id"], now, rec["remaining_sec"],
             json.dumps({"gap_before": rec["gap_sec"], "total_after": total_after,
                         "outline_change_count": proposal["outline_change_count"]},
                        ensure_ascii=False),
             json.dumps(changed, ensure_ascii=False), note),
        )
        log_event(c, now, user, "recovery_approved",
                  f"制片人批准自动压缩建议：{proposal['summary']}"
                  f" 新计划合计 {fmt_mmss(total_after)}，硬点前剩余 {fmt_mmss(rec['remaining_sec'])}",
                  detail=json.dumps({"mode": "compress"}, ensure_ascii=False))
        add_todo(c, now, f"制片人已批准压缩方案（{proposal['outline_change_count']} 处提纲改动），"
                 "开播前确认主持重交提纲", None, "host-1")
        return {"ok": True, "mode": "compress", "changed": changed}

    def apply_withdraw(c, rec, now, user, withdraw_ids, note):
        planned = planned_segments(c)
        by_id = {s["id"]: s for s in planned}
        if not withdraw_ids:
            raise HTTPException(422, "撤出方案需指定至少一个可撤段")
        for sid in withdraw_ids:
            seg = by_id.get(sid)
            if not seg:
                raise HTTPException(409, f"{sid} 不是未播计划段")
            if not seg["can_withdraw"] or seg["must_play"]:
                raise HTTPException(409, f"「{seg['title']}」不允许撤出（必播或未开放撤出）")
        keep = [s for s in planned if s["id"] not in withdraw_ids]
        total = sum(int(s["duration_sec"]) for s in keep)
        guard_plan_total(c, total)
        withdrawn = []
        for sid in withdraw_ids:
            seg = by_id[sid]
            reason = (f"因 12:12 硬点前仅余 {fmt_mmss(rec['remaining_sec'])}，"
                      "制片人批准整段撤出；其余栏目维持完整讲述。稿件保留并归档，记为未播。")
            c.execute(
                "UPDATE segments SET status='withdrawn', disposition='withdrawn',"
                " unplayed_reason=?, withdrawal_reason=?, outline_status='confirmed' WHERE id=?",
                (reason, note or "制片人批准整段撤出", sid),
            )
            withdrawn.append({"id": sid, "title": seg["title"],
                              "duration_sec": seg["duration_sec"],
                              "unplayed_reason": reason, "script_kept": True})
            log_event(c, now, user, "withdraw_approved",
                      f"制片人批准撤出「{seg['title']}」（{fmt_mmss(seg['duration_sec'])}），"
                      f"未播原因已记录；稿件 v{seg['script_version']} 保留归档", sid)
            add_todo(c, now, f"撤段归档：「{seg['title']}」稿件留档并通知记者与主持", sid, "prod-1")
            refresh = c.execute(
                "SELECT * FROM todos WHERE auto=1 AND status='open' AND segment_id=?", (sid,)).fetchall()
            for t in refresh:
                c.execute("UPDATE todos SET status='done' WHERE id=?", (t["id"],))
        c.execute(
            "INSERT INTO approvals (mode,approved_by,at_sec,available_sec,summary_json,items_json,note)"
            " VALUES (?,?,?,?,?,?,?)",
            ("withdraw", user["id"], now, rec["remaining_sec"],
             json.dumps({"removed_count": len(withdrawn),
                         "present_count": len(keep),
                         "total_after": total}, ensure_ascii=False),
             json.dumps(withdrawn, ensure_ascii=False),
             note or "制片人手工选择整段撤出"),
        )
        log_event(c, now, user, "recovery_approved",
                  f"制片人批准整段撤出方案：撤出 {'、'.join(w['title'] for w in withdrawn)}，"
                  f"保留 {len(keep)} 段合计 {fmt_mmss(total)}，与剩余时间一致")
        return {"ok": True, "mode": "withdraw", "withdrawn": withdrawn}

    def apply_manual(c, rec, now, user, body: ManualPlanIn):
        planned = planned_segments(c)
        by_id = {s["id"]: s for s in planned}
        withdraw_ids = list(body.withdraw_ids)
        for sid in withdraw_ids:
            seg = by_id.get(sid)
            if not seg:
                raise HTTPException(409, f"{sid} 不是未播计划段")
            if not seg["can_withdraw"] or seg["must_play"]:
                raise HTTPException(409, f"「{seg['title']}」不允许撤出")
        if withdraw_ids:
            keep = [s for s in planned if s["id"] not in withdraw_ids]
            total = sum(int(s["duration_sec"]) for s in keep)
            guard_plan_total(c, total)
            for sid in withdraw_ids:
                seg = by_id[sid]
                reason = ("人工调整合法组合：为在 12:12 硬点前收口，制片人撤出该段，"
                          "稿件保留并记为未播。")
                c.execute(
                    "UPDATE segments SET status='withdrawn', disposition='withdrawn',"
                    " unplayed_reason=?, withdrawal_reason=?, outline_status='confirmed' WHERE id=?",
                    (reason, body.note or "制片人手工调整组合撤出", sid),
                )
                log_event(c, now, user, "withdraw_approved",
                          f"制片人手工组合撤出「{seg['title']}」，稿件保留归档", sid)
                add_todo(c, now, f"撤段归档：「{seg['title']}」稿件留档并通知记者与主持", sid, "prod-1")
            planned = [s for s in planned if s["id"] not in withdraw_ids]
            c.execute(
                "INSERT INTO approvals (mode,approved_by,at_sec,available_sec,summary_json,items_json,note)"
                " VALUES (?,?,?,?,?,?,?)",
                ("withdraw", user["id"], now, rec["remaining_sec"],
                 json.dumps({"removed_count": len(withdraw_ids), "present_count": len(planned),
                             "total_after": total}, ensure_ascii=False),
                 json.dumps([
                     {"id": sid, "title": by_id[sid]["title"],
                      "duration_sec": by_id[sid]["duration_sec"],
                      "unplayed_reason": "人工调整合法组合：硬点前收口，该段整段撤出；稿件保留并记为未播。"}
                     for sid in withdraw_ids
                 ], ensure_ascii=False),
                 body.note or "制片人手工选择整段撤出"),
            )
        if body.durations:
            given = {d.id: int(d.duration_sec) for d in body.durations}
            planned_ids = {s["id"] for s in planned}
            if set(given) != planned_ids:
                raise HTTPException(409, "手工时长必须覆盖全部未撤计划段，且不得包含已撤段")
            total = 0
            changes = []
            for seg in planned:
                dur = given[seg["id"]]
                if seg["must_play"] and dur != int(seg["duration_sec"]):
                    raise HTTPException(409, f"必播段「{seg['title']}」不能改时长")
                if dur < int(seg["min_sec"]):
                    raise HTTPException(409, f"「{seg['title']}」低于允许最短时长 {fmt_mmss(seg['min_sec'])}")
                if dur > int(seg["expected_sec"]):
                    raise HTTPException(409, f"「{seg['title']}」不能超过原预计时长 {fmt_mmss(seg['expected_sec'])}")
                if not seg["compressible"] and dur != int(seg["duration_sec"]):
                    raise HTTPException(409, f"「{seg['title']}」不可压缩，只能整段保留或撤出")
                total += dur
            guard_plan_total(c, total)
            for seg in planned:
                dur = given[seg["id"]]
                if dur == int(seg["duration_sec"]):
                    continue
                pts = points_of(seg)
                new_pts, item_changes, leftover = compress_points(pts, dur)
                if leftover > 0:
                    raise HTTPException(409, f"「{seg['title']}」提纲要点不足以压缩到 {fmt_mmss(dur)}")
                c.execute(
                    "UPDATE segments SET duration_sec=?, outline_status='needs_reconfirm',"
                    " outline_points=?, outline_diff=?, outline_note=? WHERE id=?",
                    (dur, json.dumps(new_pts, ensure_ascii=False),
                     json.dumps(item_changes, ensure_ascii=False),
                     f"制片人手工压缩 {fmt_mmss(seg['duration_sec'])}→{fmt_mmss(dur)}，"
                     f"提纲 {len(item_changes)} 处需主持重新确认", seg["id"]),
                )
                changes.append({"id": seg["id"], "title": seg["title"],
                                "from_sec": seg["duration_sec"], "to_sec": dur,
                                "changes": item_changes})
                log_event(c, now, user, "compress_approved",
                          f"制片人手工调整「{seg['title']}」至 {fmt_mmss(dur)}，"
                          f"提纲需改 {len(item_changes)} 处", seg["id"])
                add_todo(c, now, f"「{seg['title']}」手工压缩后需重新确认提纲", seg["id"], "host-1")
            c.execute(
                "INSERT INTO approvals (mode,approved_by,at_sec,available_sec,summary_json,items_json,note)"
                " VALUES (?,?,?,?,?,?,?)",
                ("manual", user["id"], now, rec["remaining_sec"],
                 json.dumps({"total_after": total}, ensure_ascii=False),
                 json.dumps(changes, ensure_ascii=False), body.note or "制片人手工调整合法组合"),
            )
            log_event(c, now, user, "recovery_approved",
                      f"制片人手工调整合法组合，合计 {fmt_mmss(total)}，与硬点前剩余一致")
        bump_version(c)
        return {"ok": True, "mode": "manual"}

    @app.post("/api/recovery/approve")
    def approve_recovery(body: ApproveIn, user=Depends(require("producer", "director"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                rec = require_recoverable(c)
                if body.mode == "compress":
                    return apply_compress(c, rec, now, user, body.note)
                return apply_withdraw(c, rec, now, user, body.withdraw_ids, body.note)
        finally:
            c.close()

    @app.post("/api/recovery/manual")
    def manual_plan(body: ManualPlanIn, user=Depends(require("producer", "director"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                rec = require_recoverable(c)
                if not body.durations and not body.withdraw_ids:
                    raise HTTPException(422, "手工方案需包含时长调整或撤段")
                return apply_manual(c, rec, now, user, body)
        finally:
            c.close()

    # ---------------------------------------------------------------- todos / events
    @app.get("/api/todos")
    def get_todos(user=Depends(current_user)):
        c = connect()
        try:
            return {"todos": list_todos(c)}
        finally:
            c.close()

    @app.post("/api/todos")
    def create_todo(body: TodoIn, user=Depends(require("producer", "director"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                add_todo(c, now, body.text, body.segment_id, user["id"], auto=False)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/todos/{tid}/done")
    def done_todo(tid: int, user=Depends(require("producer", "director"))):
        c = connect()
        try:
            with write_tx(c):
                now, _ = clock_now(c)
                c.execute("UPDATE todos SET status='done' WHERE id=? AND status='open'", (tid,))
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/todos/{tid}/reopen")
    def reopen_todo(tid: int, user=Depends(require("producer", "director"))):
        c = connect()
        try:
            with write_tx(c):
                c.execute("UPDATE todos SET status='open' WHERE id=?", (tid,))
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.get("/api/events")
    def get_events(user=Depends(current_user)):
        c = connect()
        try:
            return {"events": list_events(c)}
        finally:
            c.close()

    @app.get("/api/facts")
    def get_facts(user=Depends(current_user)):
        c = connect()
        try:
            return {"facts": list_facts(c)}
        finally:
            c.close()

    @app.get("/api/recovery")
    def get_recovery(user=Depends(current_user)):
        c = connect()
        try:
            return {"recovery": recovery_view(c)}
        finally:
            c.close()

    @app.get("/api/audio/{sid}/tone.wav", include_in_schema=False)
    def audio_tone(sid: str, user=Depends(current_user)):
        from .audio import TONE_WAV

        return StreamingResponse(iter([TONE_WAV]), media_type="audio/wav",
                                 headers={"Content-Disposition": f'inline; filename="{sid}.wav"'})

    # ---------------------------------------------------------------- hotline
    @app.get("/api/hotline")
    def hotline_view(user=Depends(current_user)):
        c = connect()
        try:
            hotline.sync_clock(c)
            return {"hotline": hotline.hotline_state(c, user)}
        finally:
            c.close()

    @app.post("/api/hotline/clock/start")
    def hotline_clock_start(user=Depends(require("director", "operator"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.start_hotline_clock(c, user)
                bump_version(c)
                return {"ok": True, "now_sec": hotline.hotline_now(c)[0]}
        finally:
            c.close()

    @app.post("/api/hotline/clock/pause")
    def hotline_clock_pause(user=Depends(require("director", "operator"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.pause_hotline_clock(c, user)
                bump_version(c)
                return {"ok": True, "now_sec": hotline.hotline_now(c)[0]}
        finally:
            c.close()

    @app.post("/api/hotline/clock/advance")
    def hotline_clock_advance(body: HotlineAdvanceIn, user=Depends(require("director", "operator"))):
        c = connect()
        try:
            with write_tx(c):
                target = hotline.advance_hotline_clock(c, user, body.seconds)
                bump_version(c)
                return {"ok": True, "now_sec": target}
        finally:
            c.close()

    @app.post("/api/hotline/end")
    def hotline_end(user=Depends(require("director", "producer"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.end_hotline_program(c, user)
                bump_version(c)
                return {"ok": True, "hotline": hotline.hotline_state(c, user)["review"]}
        finally:
            c.close()

    @app.post("/api/hotline/calls")
    def hotline_register(body: CallRegisterIn, user=Depends(require("operator"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                out = hotline.register_call(c, user, body.display_name.strip(),
                                            body.topic.strip(), body.contact_real.strip())
                bump_version(c)
                return out
        finally:
            c.close()

    @app.post("/api/hotline/calls/consent")
    def hotline_consent(body: ConsentIn, user=Depends(require("operator"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.set_consent(c, user, body.call_id, body.consent)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/hotline/calls/connect")
    def hotline_connect(body: CallIdIn, user=Depends(require("operator"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.connect_call(c, user, body.call_id)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/hotline/calls/disconnect")
    def hotline_disconnect(body: DisconnectIn,
                           user=Depends(require("operator", "director", "safety"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.disconnect_call(c, user, body.call_id, body.reason)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/hotline/caller-text")
    def hotline_caller_text(body: CallerTextIn, user=Depends(require("operator", "safety"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                out = hotline.add_caller_segment(c, user, body.call_id, body.text)
                bump_version(c)
                return out
        finally:
            c.close()

    @app.post("/api/hotline/host-text")
    def hotline_host_text(body: HostTextIn, user=Depends(require("host", "director"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                out = hotline.add_host_segment(c, user, body.text)
                bump_version(c)
                return out
        finally:
            c.close()

    @app.post("/api/hotline/flag")
    def hotline_flag(body: FlagIn, user=Depends(require("safety"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                out = hotline.flag_segment(c, user, body.segment_id, body.reason)
                bump_version(c)
                return out
        finally:
            c.close()

    @app.post("/api/hotline/safety/offline")
    def hotline_safety_offline(user=Depends(require("safety", "director"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.set_safety_offline(c, user)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/hotline/safety/online")
    def hotline_safety_online(body: SafetyResumeIn, user=Depends(require("safety"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.set_safety_online(c, user, body.call_id,
                                          body.confirm_same_call, body.confirm_consent)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/hotline/hold/release")
    def hotline_hold_release(body: HoldReleaseIn,
                             user=Depends(require("safety", "producer", "director"))):
        c = connect()
        try:
            with write_tx(c):
                hotline.sync_clock(c)
                hotline.release_hold(c, user, body.note)
                bump_version(c)
                return {"ok": True}
        finally:
            c.close()

    # ---------------------------------------------------------------- static
    static_dir = os.path.join(os.path.dirname(__file__), "..", "static")
    if os.path.isdir(static_dir):
        app.mount("/assets", StaticFiles(directory=os.path.join(static_dir, "assets")), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            index = os.path.join(static_dir, "index.html")
            if path and os.path.exists(os.path.join(static_dir, path)):
                return FileResponse(os.path.join(static_dir, path))
            return FileResponse(index)

    return app


app = create_app()
