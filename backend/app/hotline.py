"""Hotline intake and safe-broadcast pipeline.

音路选择（开发者确定，全应用只实现这一套）：**分路延时**。

- 来电（caller）支路先进 10 秒观察缓冲；主持人返听与听众支路都只取“观察窗到期且未被
  切除”的来电，因此主持人听到对方比真实时刻晚 10 秒，任何接口都取不到来电原路。
- 主持人（host）发言不缓冲，origin 秒即时进入听众支路。
- 切除某一来电秒只替换该秒的来电，同秒主持内容保留；空缺由预先批准的台号填充。
- 安全员在释放前标记即阻断（cut）；释放后才发现则该秒已暴露（exposed），如实记录、
  立即停掉该通话后续并交编辑处置，不伪造撤回。

所有“音频”都是带来源、通话号与生成时刻的一秒文本片段，服务端时钟可手动推进，也可后台
按真实秒自动走；网页暂停或刷新不影响服务端时间。
"""

from __future__ import annotations

import json

from fastapi import HTTPException

from .db import (
    HOTLINE_DELAY_SEC, STATION_FILLER_TEXT, PROGRAM_ID,
    hotline_now, set_hotline_clock, write_tx,
)

DELAY = HOTLINE_DELAY_SEC

# 通话状态终态：未同意/已撤回/已结束/已断开都不能再次接入
_CALL_TERMINAL = {"disconnected", "rejected", "ended"}


def sync_clock(conn, actor=None) -> int:
    """时钟走动时按真实时间锚点懒推进到当前整秒，并落定到期观察窗。

    节目时钟把基准存在库内（hotline_real_ms），因此网页暂停/刷新、甚至进程重启都不会
    停止服务端时间；暂停态则只能由手动推进接口改变秒数。连接已在事务中时复用该事务，
    否则自行开一个写事务，避免嵌套 BEGIN IMMEDIATE。
    """
    now, running = hotline_now(conn)
    cur = int(now)
    last = conn.execute(
        "SELECT hotline_clock_sec AS s FROM programs WHERE id=?", (PROGRAM_ID,)
    ).fetchone()["s"]
    if not (running and cur > int(last)):
        return 0
    if conn.in_transaction:
        return _advance(conn, cur, actor)
    with write_tx(conn):
        return _advance(conn, cur, actor)


# --------------------------------------------------------------------------- low level
def _is_held(conn) -> bool:
    return bool(conn.execute(
        "SELECT safety_hold AS x FROM programs WHERE id=?", (PROGRAM_ID,)
    ).fetchone()["x"])


def _program_ended(conn) -> bool:
    return bool(conn.execute(
        "SELECT hotline_ended AS x FROM programs WHERE id=?", (PROGRAM_ID,)
    ).fetchone()["x"])


def _log(conn, now, actor, type_: str, message: str, call_id=None, segment_id=None, detail=None):
    conn.execute(
        "INSERT INTO hotline_actions (at_sec,actor_id,actor_name,type,call_id,segment_id,message,detail_json)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (now, actor["id"] if actor else None, actor["name"] if actor else "系统",
         type_, call_id, segment_id, message,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None),
    )


def _next_call_no(conn) -> str:
    row = conn.execute("SELECT COUNT(*) AS n FROM hotline_calls").fetchone()
    return f"HL-{row['n'] + 1:03d}"


def _get_call(conn, call_id: str):
    row = conn.execute("SELECT * FROM hotline_calls WHERE id=?", (call_id,)).fetchone()
    if not row:
        raise HTTPException(404, "热线通话不存在")
    return dict(row)


def _connected_call(conn):
    row = conn.execute(
        "SELECT * FROM hotline_calls WHERE status='connected' ORDER BY connected_at_sec DESC, id"
    ).fetchone()
    return dict(row) if row else None


# --------------------------------------------------------------------------- tick engine
def _release_caller_segment(conn, seg, now: int) -> None:
    """观察窗到期，落定一条来电片段。

    切除（安全员标记）或安全员离线/无人观察，都在“释放前”阻断并补预先批准台号；
    只有观察岗在线且未标记的片段才正常放行。绝不在无人观察时冒称正常播出。
    """
    call = conn.execute("SELECT * FROM hotline_calls WHERE id=?", (seg["call_id"],)).fetchone()
    call_status = dict(call)["status"] if call else "ended"
    detail = {"call_no": seg["call_no"], "origin_sec": seg["origin_sec"], "source": "caller"}
    offline_block = not seg["cut"] and not _safety_active(conn)
    blocked = seg["cut"] or offline_block
    if blocked:
        if offline_block:
            conn.execute(
                "UPDATE hotline_segments SET cut=1, cut_at_sec=?, disposition='cut',"
                " released_sec=?, resolved_at_sec=? WHERE id=?",
                (now, now, now, seg["id"]),
            )
            log_type, log_msg = (
                "safety_offline_block",
                f"第 {now} 秒：安全员离线/无人观察，来电 {seg['call_no']} 第 {seg['origin_sec']} 秒"
                "默认阻断（不冒称正常播出），听众该秒听预先批准台号填充",
            )
        else:
            conn.execute(
                "UPDATE hotline_segments SET disposition='cut', released_sec=?, resolved_at_sec=? WHERE id=?",
                (now, now, seg["id"]),
            )
            log_type, log_msg = (
                "filler_play",
                f"第 {now} 秒：来电 {seg['call_no']} 第 {seg['origin_sec']} 秒已在释放前切除，"
                "听众该秒听到预先批准台号填充",
            )
        conn.execute(
            "INSERT INTO hotline_segments (call_id,call_no,source,origin_sec,text,disposition,"
            "released_sec,resolved_at_sec) VALUES (?,?,?,?,?,?,?,?)",
            (seg["call_id"], seg["call_no"], "filler", now, STATION_FILLER_TEXT,
             "filler", now, now),
        )
        _log(conn, now, None, log_type, log_msg, seg["call_id"], seg["id"], detail)
    else:
        conn.execute(
            "UPDATE hotline_segments SET disposition='aired', released_sec=?, resolved_at_sec=? WHERE id=?",
            (now, now, seg["id"]),
        )
        _log(conn, now, None, "caller_release",
             f"第 {now} 秒：来电 {seg['call_no']} 第 {seg['origin_sec']} 秒通过 10 秒观察，正常放行",
             seg["call_id"], seg["id"], detail)
    # 通话已在缓冲期内断开/结束：未被切除且仍 pending 的其余片段稍后由 flush 统一处理
    if call_status in _CALL_TERMINAL:
        _flush_terminated(conn, seg["call_id"], now)


def _flush_terminated(conn, call_id: str, now: int) -> None:
    """来电断开/节目结束时，处理该通话尚未播出的观察缓冲。

    仍在观察窗内的来电没有机会走完 10 秒：已被切除的记 cut 并补台号；未标记的如实记为
    dropped（未播），不冒充正常播出，也不偷偷释放。
    """
    pending = conn.execute(
        "SELECT * FROM hotline_segments WHERE call_id=? AND source='caller' AND disposition='pending'"
        " ORDER BY origin_sec", (call_id,),
    ).fetchall()
    call = conn.execute("SELECT * FROM hotline_calls WHERE id=?", (call_id,)).fetchone()
    call_no = dict(call)["call_no"] if call else call_id
    for r in pending:
        seg = dict(r)
        detail = {"call_no": call_no, "origin_sec": seg["origin_sec"], "reason": "buffered_at_end"}
        if seg["cut"]:
            conn.execute(
                "UPDATE hotline_segments SET disposition='cut', resolved_at_sec=? WHERE id=?",
                (now, seg["id"]),
            )
            conn.execute(
                "INSERT INTO hotline_segments (call_id,call_no,source,origin_sec,text,disposition,"
                "released_sec,resolved_at_sec) VALUES (?,?,?,?,?,?,?,?)",
                (call_id, call_no, "filler", now, STATION_FILLER_TEXT,
                 "filler", now, now),
            )
            _log(conn, now, None, "filler_play",
                 f"通话 {call_no} 结束时，第 {seg['origin_sec']} 秒已切除片段补台号填充",
                 call_id, seg["id"], detail)
        else:
            conn.execute(
                "UPDATE hotline_segments SET disposition='dropped', resolved_at_sec=? WHERE id=?",
                (now, seg["id"]),
            )
            _log(conn, now, None, "buffer_dropped",
                 f"通话 {call_no} 第 {seg['origin_sec']} 秒仍在观察缓冲、尚未播出，随结束记为未播（dropped）",
                 call_id, seg["id"], detail)


def _tick_locked(conn, now: int) -> None:
    """把所有“观察窗在 now 秒到期”的来电片段落定。"""
    due = conn.execute(
        "SELECT * FROM hotline_segments WHERE source='caller' AND disposition='pending'"
        " AND origin_sec + ? <= ? ORDER BY origin_sec, id", (DELAY, now),
    ).fetchall()
    for r in due:
        _release_caller_segment(conn, dict(r), now)


def _advance(conn, target_now: int, actor=None) -> int:
    """把热线时钟从当前整秒推进到 target_now，逐秒落定观察窗。返回推进的秒数。"""
    start = int(hotline_now(conn)[0])
    if target_now < start:
        raise HTTPException(409, "服务端时钟不能回拨")
    if target_now == start:
        return 0
    set_hotline_clock(conn, float(target_now), hotline_now(conn)[1])
    for sec in range(start + 1, target_now + 1):
        _tick_locked(conn, sec)
    return target_now - start


# --------------------------------------------------------------------------- registration / consent
def register_call(conn, actor, display_name: str, topic: str, contact_real: str) -> dict:
    now = hotline_now(conn)[0]
    call_id = f"call-{int(now * 1000)}-{conn.execute('SELECT COUNT(*) n FROM hotline_calls').fetchone()['n'] + 1}"
    call_no = _next_call_no(conn)
    conn.execute(
        "INSERT INTO hotline_calls (id,call_no,display_name,topic,contact_real,consent,registered_by,"
        "registered_at_sec,status) VALUES (?,?,?,?,?,?,?,?,'queued')",
        (call_id, call_no, display_name, topic, contact_real, 0, actor["id"], now),
    )
    _log(conn, now, actor, "call_register",
         f"接线员登记来电 {call_no}：公开称呼「{display_name}」，话题「{topic or '未填'}」，待确认连线同意",
         call_id, detail={"call_no": call_no, "topic": topic})
    return {"call_id": call_id, "call_no": call_no}


def set_consent(conn, actor, call_id: str, consent: bool) -> None:
    now = hotline_now(conn)[0]
    call = _get_call(conn, call_id)
    if call["status"] in _CALL_TERMINAL:
        raise HTTPException(409, f"通话 {call['call_no']} 已{_status_cn(call['status'])}，不能再变更同意或接入")
    if consent:
        conn.execute(
            "UPDATE hotline_calls SET consent=1, consent_at_sec=?, consent_withdrawn=0, withdrawn_at_sec=NULL"
            " WHERE id=?", (now, call_id),
        )
        _log(conn, now, actor, "consent_given",
             f"来电 {call['call_no']} 确认本次连线同意，可进入接线队列", call_id)
    else:
        conn.execute(
            "UPDATE hotline_calls SET consent=0, consent_withdrawn=1, withdrawn_at_sec=? WHERE id=?",
            (now, call_id),
        )
        if call["status"] == "connected":
            _disconnect_locked(conn, call, now, actor, "来电者撤回连线同意")
        else:
            _log(conn, now, actor, "consent_withdrawn",
                 f"来电 {call['call_no']} 撤回连线同意，接线队列中不可接入", call_id)


def connect_call(conn, actor, call_id: str) -> None:
    now = hotline_now(conn)[0]
    if _program_ended(conn):
        raise HTTPException(409, "热线节目已结束，不能再接入新通话")
    call = _get_call(conn, call_id)
    if call["status"] in _CALL_TERMINAL:
        raise HTTPException(409, f"通话 {call['call_no']} 已{_status_cn(call['status'])}，不能再次接入")
    if call["status"] == "connected":
        raise HTTPException(409, f"通话 {call['call_no']} 已在接入中")
    if not call["consent"] or call["consent_withdrawn"]:
        raise HTTPException(403, f"来电 {call['call_no']} 未同意本次连线（或已撤回），接线员不能误接")
    if _connected_call(conn):
        raise HTTPException(409, "当前已有接入中的通话，请先断开当前通话再接入下一通")
    conn.execute(
        "UPDATE hotline_calls SET status='connected', connected_at_sec=? WHERE id=?", (now, call_id),
    )
    _log(conn, now, actor, "call_connect",
         f"接线员接入来电 {call['call_no']}（{call['display_name']}），主持仅可见获准话题", call_id,
         detail={"call_no": call["call_no"], "topic": call["topic"]})


def disconnect_call(conn, actor, call_id: str | None, reason: str) -> None:
    now = hotline_now(conn)[0]
    call = _get_call(conn, call_id) if call_id else _connected_call(conn)
    if not call:
        raise HTTPException(404, "没有可断开的通话")
    if call["status"] in _CALL_TERMINAL:
        raise HTTPException(409, f"通话 {call['call_no']} 已处于终态 {_status_cn(call['status'])}")
    _disconnect_locked(conn, call, now, actor, reason)


def _disconnect_locked(conn, call: dict, now: float, actor, reason: str) -> None:
    conn.execute(
        "UPDATE hotline_calls SET status='disconnected', disconnected_at_sec=?, end_reason=? WHERE id=?",
        (now, reason, call["id"]),
    )
    _log(conn, now, actor, "call_disconnect",
         f"来电 {call['call_no']} 断开：{reason}；立即处理尚未播出的观察缓冲", call["id"],
         detail={"call_no": call["call_no"], "reason": reason})
    _flush_terminated(conn, call["id"], int(now))


def _status_cn(status: str) -> str:
    return {
        "queued": "排队", "connected": "接入", "disconnected": "断开",
        "rejected": "拒接", "ended": "结束",
    }.get(status, status)


# --------------------------------------------------------------------------- text injection
def add_caller_segment(conn, actor, call_id: str | None, text: str) -> dict:
    now_sec, _ = hotline_now(conn)
    now = int(now_sec)
    call = _get_call(conn, call_id) if call_id else _connected_call(conn)
    if not call:
        raise HTTPException(409, "当前没有接入中的通话，无法录入来电文本")
    if call["status"] != "connected":
        raise HTTPException(409, f"通话 {call['call_no']} 未在接入中（{_status_cn(call['status'])}），不能录入")
    if not call["consent"] or call["consent_withdrawn"]:
        raise HTTPException(403, "同意缺失或已撤回，该通话内容不能进入播出链路")
    if _is_held(conn):
        raise HTTPException(409, "处于安全冻结（迟发现暴露待编辑处置），暂停新热线内容")
    if _program_ended(conn):
        raise HTTPException(409, "热线节目已结束，不能再录入来电内容")
    origin = now
    exists = conn.execute(
        "SELECT id FROM hotline_segments WHERE call_no=? AND source='caller' AND origin_sec=?",
        (call["call_no"], origin),
    ).fetchone()
    if exists:
        raise HTTPException(409, f"通话 {call['call_no']} 第 {origin} 秒已存在来电片段，每秒一条")
    # 安全员离线/观察岗无人：原文仍登记供审计，但落库即默认拒绝（cut），观察窗到期必然
    # 只播预先批准台号，绝不冒称正常播出；恢复观察只对其后新片段生效。
    offline = not _safety_active(conn)
    cur = conn.execute(
        "INSERT INTO hotline_segments (call_id,call_no,source,origin_sec,text,disposition,"
        "cut,cut_at_sec) VALUES (?,?,?,?,?,'pending',?,?)",
        (call["id"], call["call_no"], "caller", origin, text,
         1 if offline else 0, now if offline else None),
    )
    if offline:
        _log(conn, now, actor, "caller_text_blocked_offline",
             f"第 {origin} 秒录入来电 {call['call_no']} 文本时安全员离线：原文留档但默认拒绝，"
             f"第 {origin + DELAY} 秒只播台号填充，不冒称正常播出",
             call["id"], cur.lastrowid, {"call_no": call["call_no"], "origin_sec": origin})
    else:
        _log(conn, now, actor, "caller_text",
             f"第 {origin} 秒录入来电 {call['call_no']} 文本，进入 {DELAY} 秒观察缓冲（主持与听众暂不可闻）",
             call["id"], cur.lastrowid, {"call_no": call["call_no"], "origin_sec": origin})
    return {"segment_id": cur.lastrowid, "origin_sec": origin,
            "release_at_sec": origin + DELAY, "blocked_offline": offline}


def add_host_segment(conn, actor, text: str) -> dict:
    now_sec, _ = hotline_now(conn)
    now = int(now_sec)
    if _program_ended(conn):
        raise HTTPException(409, "热线节目已结束，不能再录入主持发言")
    exists = conn.execute(
        "SELECT id FROM hotline_segments WHERE source='host' AND origin_sec=?", (now,)
    ).fetchone()
    if exists:
        raise HTTPException(409, f"第 {now} 秒已存在主持发言，每秒一条")
    cur = conn.execute(
        "INSERT INTO hotline_segments (call_id,call_no,source,origin_sec,text,disposition,released_sec,resolved_at_sec)"
        " VALUES (NULL,'STUDIO','host',?,?, 'host_live',?,?)",
        (now, text, now, now),
    )
    _log(conn, now, actor, "host_text",
         f"第 {now} 秒主持发言即时进入听众支路（不缓冲、不受来电切除牵连）",
         None, cur.lastrowid, {"origin_sec": now})
    return {"segment_id": cur.lastrowid, "origin_sec": now}


# --------------------------------------------------------------------------- safety officer
def _safety_active(conn) -> bool:
    return bool(conn.execute(
        "SELECT safety_online AS x FROM programs WHERE id=?", (PROGRAM_ID,)
    ).fetchone()["x"])


def flag_segment(conn, actor, segment_id: int, reason: str) -> dict:
    now = hotline_now(conn)[0]
    seg_row = conn.execute("SELECT * FROM hotline_segments WHERE id=?", (segment_id,)).fetchone()
    if not seg_row:
        raise HTTPException(404, "片段不存在")
    seg = dict(seg_row)
    if seg["source"] != "caller":
        raise HTTPException(409, "只有来电片段需要安全观察，主持发言与台号填充不可标记")
    detail = {"call_no": seg["call_no"], "origin_sec": seg["origin_sec"], "reason": reason}
    if seg["disposition"] == "pending":
        # 释放前标记：阻断，观察窗到期时切除并补台号；重复标记保持幂等
        if not seg["flagged"]:
            conn.execute(
                "UPDATE hotline_segments SET flagged=1, flagged_at_sec=?, flagged_by=?, cut=1, cut_at_sec=?"
                " WHERE id=?", (now, actor["id"], now, segment_id),
            )
            _log(conn, now, actor, "safety_flag",
                 f"安全员在释放前标记来电 {seg['call_no']} 第 {seg['origin_sec']} 秒含隐私，"
                 f"将在第 {seg['origin_sec'] + DELAY} 秒切除并补台号（不释放原文）",
                 seg["call_id"], segment_id, detail)
        else:
            _log(conn, now, actor, "safety_flag_duplicate",
                 f"来电 {seg['call_no']} 第 {seg['origin_sec']} 秒已标记切除，重复操作不改变结果",
                 seg["call_id"], segment_id, detail)
        return {"result": "cut_before_release", "release_at_sec": seg["origin_sec"] + DELAY}
    if seg["disposition"] == "aired":
        # 释放后才发现：已经公开，不能伪造撤回
        conn.execute(
            "UPDATE hotline_segments SET flagged=1, flagged_at_sec=?, flagged_by=?, disposition='exposed',"
            " exposed_at_sec=?, exposure_handled=0 WHERE id=?",
            (now, actor["id"], now, segment_id),
        )
        conn.execute("UPDATE programs SET safety_hold=1 WHERE id=?", (PROGRAM_ID,))
        _log(conn, now, actor, "late_exposure",
             f"安全员在第 {int(now)} 秒才发现来电 {seg['call_no']} 第 {seg['origin_sec']} 秒隐私，"
             f"该秒已于第 {seg['released_sec']} 秒公开播出（暴露），不伪造撤回；立即冻结该通话后续并交编辑处置",
             seg["call_id"], segment_id, detail)
        _hold_call_future(conn, seg, now, actor)
        return {"result": "exposed_late", "released_sec": seg["released_sec"]}
    raise HTTPException(409, f"片段当前处置为 {seg['disposition']}，不能再标记")


def _hold_call_future(conn, exposed_seg: dict, now: float, actor) -> None:
    """迟发现暴露后，停掉同一通话尚未播出的后续，交编辑处置。"""
    rows = conn.execute(
        "SELECT * FROM hotline_segments WHERE call_id=? AND source='caller' AND disposition='pending'"
        " AND origin_sec > ? ORDER BY origin_sec", (exposed_seg["call_id"], exposed_seg["origin_sec"]),
    ).fetchall()
    for r in rows:
        seg = dict(r)
        conn.execute(
            "UPDATE hotline_segments SET disposition='dropped', resolved_at_sec=? WHERE id=?",
            (now, seg["id"]),
        )
        _log(conn, now, actor, "post_exposure_hold",
             f"因 {exposed_seg['call_no']} 出现迟发现暴露，该通话第 {seg['origin_sec']} 秒后续内容停播（未播，待编辑）",
             seg["call_id"], seg["id"], {"call_no": seg["call_no"], "origin_sec": seg["origin_sec"]})


def set_safety_offline(conn, actor) -> None:
    now = hotline_now(conn)[0]
    conn.execute(
        "UPDATE programs SET safety_online=0, safety_resume_call_id=NULL, safety_resume_confirmed=0 WHERE id=?",
        (PROGRAM_ID,),
    )
    _log(conn, now, actor, "safety_offline",
         "安全员离线/观察岗无人：新的热线内容保持安全填充，不冒称正常播出；恢复需确认仍在本次通话与同意范围")
    # 离线期间新片段在录入时即默认拒绝（见 add_caller_segment），到期只播台号填充


def set_safety_online(conn, actor, call_id: str, confirm_same_call: bool, confirm_consent: bool) -> None:
    now = hotline_now(conn)[0]
    call = _get_call(conn, call_id)
    if call["status"] != "connected":
        raise HTTPException(409, "恢复观察前必须确认当前仍是同一次接入通话；该通话不在接入中")
    if not call["consent"] or call["consent_withdrawn"]:
        raise HTTPException(403, "该通话同意缺失或已撤回，不能确认恢复；请先断开")
    if not (confirm_same_call and confirm_consent):
        raise HTTPException(422, "必须同时确认“仍在本次通话”和“同意仍有效”才能恢复正常播出")
    conn.execute(
        "UPDATE programs SET safety_online=1, safety_resume_call_id=?, safety_resume_confirmed=1 WHERE id=?",
        (call_id, PROGRAM_ID),
    )
    _log(conn, now, actor, "safety_online",
         f"安全员回到观察岗并确认：仍为通话 {call['call_no']}、本次连线同意有效，恢复正常播出", call_id)


def release_hold(conn, actor, note: str) -> None:
    """编辑处置完成后解除安全冻结。"""
    now = hotline_now(conn)[0]
    if not _is_held(conn):
        raise HTTPException(409, "当前没有待解除的安全冻结")
    conn.execute(
        "UPDATE hotline_segments SET exposure_handled=1, note=? WHERE disposition='exposed' AND exposure_handled=0",
        (f"编辑处置：{note}",),
    )
    conn.execute("UPDATE programs SET safety_hold=0 WHERE id=?", (PROGRAM_ID,))
    _log(conn, now, actor, "hold_released", f"编辑处置完成，解除安全冻结：{note}")


# --------------------------------------------------------------------------- clock control
def start_hotline_clock(conn, actor) -> None:
    now, running = hotline_now(conn)
    if running:
        return
    set_hotline_clock(conn, now, True)
    _log(conn, now, actor, "hotline_clock", f"热线服务端时钟开始走动（起点 {int(now)} 秒）")


def pause_hotline_clock(conn, actor) -> None:
    now, _ = hotline_now(conn)
    set_hotline_clock(conn, now, False)
    _log(conn, now, actor, "hotline_clock", "热线服务端时钟暂停（网页刷新/关闭不影响，可随时恢复）")


def advance_hotline_clock(conn, actor, seconds: int) -> int:
    if seconds <= 0:
        raise HTTPException(422, "推进秒数必须为正")
    now, running = hotline_now(conn)
    if running:
        raise HTTPException(409, "时钟走动中请先暂停，再用手动推进演练确定时间线")
    target = int(now) + seconds
    moved = _advance(conn, target, actor)
    _log(conn, target, actor, "hotline_advance", f"手动推进热线时钟 {moved} 秒到第 {target} 秒")
    return target


def end_hotline_program(conn, actor) -> None:
    now = hotline_now(conn)[0]
    conn.execute("UPDATE programs SET hotline_ended=1, hotline_running=0 WHERE id=?", (PROGRAM_ID,))
    set_hotline_clock(conn, now, False)
    connected = _connected_call(conn)
    if connected:
        conn.execute(
            "UPDATE hotline_calls SET status='ended', disconnected_at_sec=?, end_reason=? WHERE id=?",
            (now, "节目结束", connected["id"]),
        )
        _log(conn, now, actor, "call_disconnect",
             f"节目结束：来电 {connected['call_no']} 一并结束，处理未播出缓冲", connected["id"])
        _flush_terminated(conn, connected["id"], int(now))
    # 兜底：任何仍 pending 的来电片段（理论上已被上面覆盖）一律记未播
    for r in conn.execute(
        "SELECT * FROM hotline_segments WHERE disposition='pending' AND source='caller'"
    ).fetchall():
        seg = dict(r)
        conn.execute(
            "UPDATE hotline_segments SET disposition='dropped', resolved_at_sec=? WHERE id=?",
            (now, seg["id"]),
        )
    _log(conn, now, actor, "program_end", "热线节目结束，所有未播出缓冲已处理，复盘可查每条原文去向")


# --------------------------------------------------------------------------- serialization
def _segments_for_timeline(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM hotline_segments ORDER BY origin_sec, CASE source"
        " WHEN 'host' THEN 0 WHEN 'caller' THEN 1 WHEN 'filler' THEN 2 END, id"
    ).fetchall()
    return [dict(r) for r in rows]


def _channel_lists(segments: list[dict]):
    """构建三路屏幕：来电原路 / 主持返听 / 听众实际听到。"""
    raw_path, monitor_path, audience_path = [], [], []
    for s in segments:
        if s["source"] == "caller":
            # 来电原路：仅接线/安全岗可见，主持人接口在视图层过滤掉这一路
            raw_path.append({
                "origin_sec": s["origin_sec"], "call_no": s["call_no"], "text": s["text"],
                "disposition": s["disposition"], "flagged": bool(s["flagged"]),
                "release_at_sec": s["origin_sec"] + DELAY,
            })
            # 主持返听 = 听众支路里的来电：只有观察通过（aired）才出现，晚 DELAY 秒
            if s["disposition"] == "aired":
                monitor_path.append({
                    "at_sec": s["released_sec"], "call_no": s["call_no"],
                    "origin_sec": s["origin_sec"], "text": s["text"], "kind": "caller",
                })
        elif s["source"] == "host":
            audience_path.append({
                "at_sec": s["origin_sec"], "call_no": "STUDIO", "origin_sec": s["origin_sec"],
                "text": s["text"], "kind": "host",
            })
        elif s["source"] == "filler":
            audience_path.append({
                "at_sec": s["origin_sec"], "call_no": s["call_no"], "origin_sec": s["origin_sec"],
                "text": s["text"], "kind": "filler",
            })
    # 听众支路里，放行来电也按 released_sec 上听众时间线
    for s in segments:
        if s["source"] == "caller" and s["disposition"] == "aired":
            audience_path.append({
                "at_sec": s["released_sec"], "call_no": s["call_no"], "origin_sec": s["origin_sec"],
                "text": s["text"], "kind": "caller",
            })
    monitor_path.sort(key=lambda x: (x["at_sec"], x["kind"]))
    audience_path.sort(key=lambda x: (x["at_sec"], 0 if x["kind"] == "host" else 1))
    return raw_path, monitor_path, audience_path


def _disposition_cn(d: str) -> str:
    return {
        "pending": "观察缓冲中（未播）", "aired": "正常已播", "cut": "释放前切除（未播，补台号）",
        "exposed": "迟发现已暴露（曾公开，交编辑）", "dropped": "未播（缓冲未释放/停后续）",
        "filler": "台号填充", "host_live": "主持即时已播",
    }.get(d, d)


def build_review(conn) -> dict:
    segments = _segments_for_timeline(conn)
    counts: dict[str, int] = {}
    for s in segments:
        if s["source"] == "caller":
            counts[s["disposition"]] = counts.get(s["disposition"], 0) + 1
    caller_rows = [s for s in segments if s["source"] == "caller"]
    filler_rows = [s for s in segments if s["source"] == "filler"]
    host_rows = [s for s in segments if s["source"] == "host"]
    legal_loss = sum(1 for s in caller_rows if s["disposition"] == "cut")
    exposed = sum(1 for s in caller_rows if s["disposition"] == "exposed")
    aired = sum(1 for s in caller_rows if s["disposition"] == "aired")
    not_played = sum(1 for s in caller_rows if s["disposition"] in ("cut", "dropped", "pending"))
    # 主持等待：每条放行来电相对其真实时刻晚了 DELAY 秒
    host_wait = aired * DELAY
    program_delay = DELAY  # 分路方式下，来电支路固定晚 10 秒，主持支路即时
    items = [{
        "segment_id": s["id"], "call_no": s["call_no"], "origin_sec": s["origin_sec"],
        "text": s["text"], "flagged": bool(s["flagged"]),
        "released_sec": s["released_sec"], "disposition": s["disposition"],
        "disposition_cn": _disposition_cn(s["disposition"]),
        "exposed_at_sec": s["exposed_at_sec"],
    } for s in caller_rows]
    return {
        "delay_sec": DELAY,
        "architecture": "split",
        "architecture_note": "分路延时：只缓冲来电 10 秒；主持发言即时上听众支路，主持返听只取观察通过的来电。",
        "counts": counts,
        "caller_total": len(caller_rows),
        "caller_aired": aired,
        "caller_cut": legal_loss,
        "caller_exposed": exposed,
        "caller_not_played": not_played,
        "filler_played": len(filler_rows),
        "host_segments": len(host_rows),
        "host_wait_sec": host_wait,
        "program_delay_sec": program_delay,
        "legal_host_content_lost_sec": 0,
        "items": items,
    }


def hotline_state(conn, user: dict) -> dict:
    """按角色过滤的热线视图。主持人/记者等拿不到真实联系方式与来电原路。"""
    now, running = hotline_now(conn)
    prog = conn.execute(
        "SELECT safety_online,safety_resume_call_id,safety_resume_confirmed,safety_hold,hotline_ended"
        " FROM programs WHERE id=?", (PROGRAM_ID,),
    ).fetchone()
    role = user["role"]
    privileged = role in ("operator", "safety", "director", "producer")
    calls = [dict(r) for r in conn.execute(
        "SELECT * FROM hotline_calls ORDER BY registered_at_sec, id")]
    if not privileged:
        for c in calls:
            c["contact_real"] = None  # 真实联系方式限接线岗（导演/制片/安全岗在演练中可见审计）
    segments = _segments_for_timeline(conn)
    raw_path, monitor_path, audience_path = _channel_lists(segments)
    if not privileged:
        # 主持人页面绝无来电原路，防止偷听后即时转述
        raw_path = []
    connected = _connected_call(conn)
    buffered = [dict(r) for r in conn.execute(
        "SELECT * FROM hotline_segments WHERE source='caller' AND disposition='pending' ORDER BY origin_sec"
    )]
    if not privileged:
        buffered = []  # 观察缓冲原文只给安全/接线岗
    actions = []
    for r in conn.execute("SELECT * FROM hotline_actions ORDER BY id DESC LIMIT 120").fetchall()[::-1]:
        d = dict(r)
        try:
            d["detail"] = json.loads(d.pop("detail_json") or "null")
        except (TypeError, ValueError):
            d["detail"] = None
        actions.append(d)
    safety_online = bool(prog["safety_online"])
    return {
        "now_sec": now,
        "clock_running": running,
        "delay_sec": DELAY,
        "architecture": "split",
        "safety_online": safety_online,
        "safety_hold": bool(prog["safety_hold"]),
        "hotline_ended": bool(prog["hotline_ended"]),
        "safety_resume_call_id": prog["safety_resume_call_id"],
        "safety_resume_confirmed": bool(prog["safety_resume_confirmed"]),
        "filler_text": STATION_FILLER_TEXT,
        "privileged": privileged,
        "connected_call_no": connected["call_no"] if connected else None,
        "connected_call_id": connected["id"] if connected else None,
        "calls": calls,
        "buffered": buffered,
        "raw_path": raw_path,
        "monitor_path": monitor_path,
        "audience_path": audience_path,
        "review": build_review(conn),
        "actions": actions,
    }
