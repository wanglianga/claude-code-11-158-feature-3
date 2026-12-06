"""Pure helpers for the recovery calculation (no DB access)."""

from __future__ import annotations

import json


def fmt(sec: int | float | None) -> str:
    if sec is None:
        return "--:--"
    s = int(round(sec))
    sign = "-" if s < 0 else ""
    s = abs(s)
    return f"{sign}{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def fmt_mmss(sec: int | float | None) -> str:
    if sec is None:
        return "--:--"
    s = int(round(sec))
    sign = "-" if s < 0 else ""
    s = abs(s)
    return f"{sign}{s // 60:02d}:{s % 60:02d}"


def points_of(row) -> list[dict]:
    raw = row["outline_points"] if hasattr(row, "keys") else row.get("outline_points")
    if isinstance(raw, list):
        return raw
    try:
        pts = json.loads(raw or "[]")
        return pts if isinstance(pts, list) else []
    except (TypeError, ValueError):
        return []


def compress_points(points: list[dict], target_sec: int) -> tuple[list[dict], list[dict], int]:
    """Trim seconds from the tail backwards so the opening questions stay intact.

    Returns (new_points, changes, leftover).
    """
    total = sum(int(p.get("sec", 0)) for p in points)
    cut = total - target_sec
    if cut <= 0:
        return [dict(p) for p in points], [], 0

    new_points: list[dict] = []
    changes: list[dict] = []
    leftover = cut
    for p in points[::-1]:
        sec = int(p.get("sec", 0))
        if leftover <= 0:
            new_points.append(dict(p))
            continue
        take = min(sec, leftover)
        leftover -= take
        new_sec = sec - take
        changes.append({
            "key": p.get("key"), "label": p.get("label"),
            "old_sec": sec, "new_sec": new_sec, "removed": new_sec <= 0,
            "delta_sec": -take,
        })
        if new_sec > 0:
            new_points.append({**p, "sec": new_sec})
    new_points.reverse()
    order = {p.get("key"): i for i, p in enumerate(points)}
    changes.sort(key=lambda c: order.get(c.get("key"), 99))
    return new_points, changes, leftover


def _schedule(rows: list[dict], now: int) -> list[dict]:
    t = now
    out = []
    for r in rows:
        start = t
        t += int(r["duration_sec"])
        out.append({**r, "plan_start_sec": start, "plan_end_sec": t})
    return out


def build_recovery(rows: list[dict], now: int, hardpoint: int, must_min_remaining: int) -> dict:
    """rows: planned segments only as plain dicts (includes outline_points JSON)."""
    remaining = max(0, int(hardpoint) - int(now))
    total = sum(int(r["duration_sec"]) for r in rows)
    gap = total - remaining
    must = [r for r in rows if r["must_play"]]
    must_min = sum(int(r["min_sec"]) for r in must)
    withdrawable = [
        {"id": r["id"], "title": r["title"], "duration_sec": int(r["duration_sec"]),
         "can_withdraw": bool(r["can_withdraw"]), "must_play": bool(r["must_play"])}
        for r in rows
    ]
    compressible = [
        {"id": r["id"], "title": r["title"], "duration_sec": int(r["duration_sec"]),
         "min_sec": int(r["min_sec"]), "expected_sec": int(r["expected_sec"]),
         "slack_sec": max(0, int(r["duration_sec"]) - int(r["min_sec"]))}
        for r in rows if r["compressible"]
    ]
    result = {
        "now_sec": int(now), "remaining_sec": remaining, "hardpoint_sec": int(hardpoint),
        "total_sec": total, "gap_sec": gap, "must_min_sec": must_min,
        "unrecoverable": must_min > remaining,
        "unrecoverable_reason": (
            f"剩余必播最短合计 {fmt_mmss(must_min)} 已超过距硬点剩余时间 {fmt_mmss(remaining)}，"
            "没有合法恢复方案；须由导播申请临时处置，不能自动删减必播段。"
            if must_min > remaining else None
        ),
        "withdraw_candidates": withdrawable,
        "compressible_candidates": compressible,
        "mode_note": "自动建议采用压缩方案（保住所有可播栏目，需主持人同步改提纲）。"
                     "撤出方案由制片人手工选择可撤段。",
    }
    if result["unrecoverable"]:
        result["proposal"] = {
            "mode": "compress", "feasible": False,
            "reason": result["unrecoverable_reason"], "items": [],
            "outline_change_count": 0, "present_count": 0, "withdrawn_count": 0,
        }
        return result

    need = max(0, total - remaining)
    slack = sum(c["slack_sec"] for c in compressible)
    feasible = need <= slack
    reason = None
    if not feasible:
        reason = (f"需要压缩 {fmt_mmss(need)}，但可压缩段余量仅 {fmt_mmss(slack)}；"
                  "请改用手工撤出方案或申请临时处置。")

    new_rows = []
    items = []
    total_changes = 0
    for r in rows:
        dur = int(r["duration_sec"])
        cut = 0
        if need > 0 and r["compressible"] and not r["must_play"]:
            room = max(0, dur - int(r["min_sec"]))
            cut = min(room, need)
            need -= cut
        new_dur = dur - cut
        nr = {**r, "duration_sec": new_dur}
        new_rows.append(nr)
        if cut > 0:
            pts = points_of(r)
            new_pts, changes, leftover = compress_points(pts, new_dur)
            total_changes += len(changes)
            items.append({
                "id": r["id"], "title": r["title"],
                "from_sec": dur, "to_sec": new_dur, "cut_sec": cut,
                "changes": changes, "outline_change_count": len(changes),
                "points_sum_before": sum(int(p.get("sec", 0)) for p in pts),
                "points_sum_after": sum(int(p.get("sec", 0)) for p in new_pts),
                "leftover_sec": leftover,
            })
        else:
            items.append({
                "id": r["id"], "title": r["title"], "from_sec": dur, "to_sec": dur,
                "cut_sec": 0, "changes": [], "outline_change_count": 0,
                "points_sum_before": sum(int(p.get("sec", 0)) for p in points_of(r)),
                "points_sum_after": sum(int(p.get("sec", 0)) for p in points_of(r)),
                "leftover_sec": 0, "preserved_full": True,
                "must_play": bool(r["must_play"]),
            })

    sched = _schedule(new_rows, now)
    for it in items:
        row = next((x for x in sched if x["id"] == it["id"]), None)
        if row:
            it["plan_start_sec"] = row["plan_start_sec"]
            it["plan_end_sec"] = row["plan_end_sec"]
    new_total = sum(int(r["duration_sec"]) for r in new_rows)
    proposal = {
        "mode": "compress",
        "feasible": feasible and need == 0,
        "reason": reason,
        "needed_sec": total - remaining,
        "remaining_sec": remaining,
        "total_after_sec": new_total,
        "gap_after_sec": new_total - remaining,
        "items": items,
        "outline_change_count": total_changes,
        "present_count": len(new_rows),
        "withdrawn_count": 0,
        "summary": (
            "四类栏目全部保留；" if len(new_rows) == 4 else f"{len(new_rows)} 段保留；"
        ) + f"共压缩 {fmt_mmss(total - remaining)}，涉及 {total_changes} 处主持人提纲改动。"
        if feasible and need == 0 else "当前预计总量已落在截止之内，无需压缩。",
        "schedule": [
            {"id": x["id"], "title": x["title"], "duration_sec": x["duration_sec"],
             "plan_start_sec": x["plan_start_sec"], "plan_end_sec": x["plan_end_sec"]}
            for x in sched
        ],
    }
    result["proposal"] = proposal
    return result
