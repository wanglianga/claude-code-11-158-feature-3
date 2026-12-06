import os
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("NEWSROOM_DB", "/tmp/placeholder.db")

from app import db as dbmod
from app.main import create_app
from app.recovery import build_recovery

HARD = 12 * 3600 + 12 * 60


@pytest.fixture()
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "test.db")
    monkeypatch.setenv("NEWSROOM_DB", path)
    with TestClient(create_app()) as c:
        c.db_path = path
        yield c


@pytest.fixture()
def client_factory(tmp_path, monkeypatch):
    path = str(tmp_path / "test.db")
    monkeypatch.setenv("NEWSROOM_DB", path)
    make = lambda: TestClient(create_app())
    with TestClient(create_app()) as c:
        c.db_path = path
        yield c, make


def h(token):
    return {"X-Token": token}


def get_state(c, token="prod-token"):
    return c.get("/api/state", headers=h(token)).json()


def approve_compress(c):
    return c.post("/api/recovery/approve", headers=h("prod-token"), json={"mode": "compress"})


def prepare_all(c):
    """Make S09/S10/S11 startable: submit scripts, audio ready, outlines confirmed."""
    c.post("/api/segments/S10/script", headers=h("rep2-token"),
           json={"content": "高温橙色预警，供电负荷创新高，已启动有序用电。"})
    c.post("/api/segments/S11/audio", headers=h("rep1-token"), json={"ready": True})
    c.post("/api/segments/S10/audio", headers=h("rep2-token"), json={"ready": True})
    for sid, pts in [
        ("S09", [{"key": "p1", "label": "错峰", "sec": 60},
                 {"key": "p2", "label": "补水", "sec": 60},
                 {"key": "p3", "label": "参与", "sec": 60}]),
        ("S10", [{"key": "p1", "label": "预警", "sec": 90},
                 {"key": "p2", "label": "保供", "sec": 90}]),
    ]:
        c.post(f"/api/segments/{sid}/outline/confirm", headers=h("host-token"),
               json={"text": "确认稿", "points": pts})


def test_seed_and_compress_proposal(client):
    st = get_state(client, "dir1-token")
    assert st["program"]["now_sec"] == 12 * 3600 + 4 * 60
    assert st["program"]["remaining_sec"] == 480
    assert len(st["facts"]) == 8
    assert st["next"]["id"] == "S09"
    rec = st["recovery"]
    assert rec["gap_sec"] == 120
    assert rec["total_sec"] == 600
    p = rec["proposal"]
    assert p["feasible"] is True
    assert p["total_after_sec"] == 480
    assert p["gap_after_sec"] == 0
    assert p["outline_change_count"] == 2
    assert p["present_count"] == 4
    durations = {i["id"]: (i["from_sec"], i["to_sec"]) for i in p["items"]}
    assert durations["S09"] == (180, 120)
    assert durations["S10"] == (180, 120)
    assert durations["S11"] == (120, 120)
    assert durations["S12"] == (120, 120)


def test_withdraw_proposal_3_3_2_and_guards(client):
    r = client.post("/api/recovery/approve", headers=h("prod-token"),
                    json={"mode": "withdraw", "withdraw_ids": ["S11"]})
    assert r.status_code == 200, r.text
    st = get_state(client)
    planned = [s for s in st["segments"] if s["status"] == "planned"]
    assert [s["id"] for s in planned] == ["S09", "S10", "S12"]
    assert sum(s["duration_sec"] for s in planned) == 480
    assert [s["duration_sec"] for s in planned] == [180, 180, 120]
    withdrawn = next(s for s in st["segments"] if s["id"] == "S11")
    assert withdrawn["status"] == "withdrawn"
    assert withdrawn["unplayed_reason"]
    assert withdrawn["script_version"] == 1  # script preserved for the archive
    assert st["recovery"]["gap_sec"] == 0
    # must-play withdrawal refused
    r2 = client.post("/api/recovery/manual", headers=h("prod-token"),
                     json={"withdraw_ids": ["S12"]})
    assert r2.status_code == 409
    # any further compression would leave a hole before the hard point
    r3 = client.post("/api/recovery/manual", headers=h("prod-token"),
                     json={"durations": [{"id": "S09", "duration_sec": 120},
                                         {"id": "S10", "duration_sec": 120},
                                         {"id": "S12", "duration_sec": 120}]})
    assert r3.status_code == 409 and "空档" in r3.json()["detail"]


def test_manual_compress_combination(client):
    r = client.post("/api/recovery/manual", headers=h("prod-token"),
                    json={"durations": [{"id": "S09", "duration_sec": 120},
                                        {"id": "S10", "duration_sec": 180},
                                        {"id": "S11", "duration_sec": 120},
                                        {"id": "S12", "duration_sec": 300}]})
    assert r.status_code == 409  # must-play S12 cannot be lengthened
    r = client.post("/api/recovery/manual", headers=h("prod-token"),
                    json={"durations": [{"id": "S09", "duration_sec": 120},
                                        {"id": "S10", "duration_sec": 120},
                                        {"id": "S11", "duration_sec": 120},
                                        {"id": "S12", "duration_sec": 120}]})
    assert r.status_code == 200, r.text
    st = get_state(client)
    s09 = next(s for s in st["segments"] if s["id"] == "S09")
    s10 = next(s for s in st["segments"] if s["id"] == "S10")
    assert s09["duration_sec"] == 120 and s09["outline_status"] == "needs_reconfirm"
    assert s10["duration_sec"] == 120 and s10["outline_status"] == "needs_reconfirm"
    assert st["recovery"]["gap_sec"] == 0
    # below the allowed minimum is refused
    r2 = client.post("/api/recovery/manual", headers=h("prod-token"),
                     json={"durations": [{"id": "S09", "duration_sec": 60},
                                         {"id": "S10", "duration_sec": 120},
                                         {"id": "S11", "duration_sec": 120},
                                         {"id": "S12", "duration_sec": 180}]})
    assert r2.status_code == 409


def test_early_stop_hole_is_reported_and_never_padded_by_shrinking(client):
    prepare_all(client)
    assert client.post("/api/director/start", headers=h("dir1-token"),
                       json={"segment_id": "S09"}).status_code == 200
    conn = dbmod.connect(client.db_path)
    dbmod.set_clock(conn, 12 * 3600 + 4 * 60 + 15, True)
    conn.close()
    assert client.post("/api/director/stop", headers=h("dir1-token"), json={}).status_code == 200
    st = get_state(client)
    assert st["recovery"]["gap_sec"] < 0, "提前结束会在硬点前留下空档"
    # growing a segment beyond its expected length is refused, so the app never
    # invents content to paper over the hole
    r = client.post("/api/recovery/manual", headers=h("prod-token"),
                    json={"durations": [{"id": "S10", "duration_sec": 300},
                                        {"id": "S11", "duration_sec": 120},
                                        {"id": "S12", "duration_sec": 120}]})
    assert r.status_code == 409
    # re-compressing further can never "claim on time" either: it would create a hole
    assert approve_compress(client).status_code == 409


def test_start_gating_and_quick_fix(client):
    st = get_state(client, "dir1-token")
    assert st["next"]["readiness"]["ready"] is False
    r = client.post("/api/director/start", headers=h("dir1-token"),
                    json={"segment_id": "S09"})
    assert r.status_code == 409
    assert "主持提纲未确认" in r.json()["detail"]
    # cannot skip ahead
    r = client.post("/api/director/start", headers=h("dir1-token"),
                    json={"segment_id": "S11"})
    assert r.status_code == 409

    prepare_all(client)
    r = client.post("/api/director/start", headers=h("dir1-token"),
                    json={"segment_id": "S09"})
    assert r.status_code == 200, r.text
    st = get_state(client)
    assert st["current"]["id"] == "S09"
    assert st["current"]["status"] == "airing"
    assert st["elapsed_live_sec"] is not None
    # clock was paused at 12:04 and restarts when the show resumes
    assert st["program"]["clock_running"] is True
    # facts snapshot of the start
    fact = next(f for f in st["facts"] if f["segment_id"] == "S09")
    assert fact["actual_start_sec"] == 12 * 3600 + 4 * 60
    assert fact["actual_end_sec"] is None


def test_concurrent_start_only_one(client, client_factory):
    prepare_all(client)
    path = client.db_path
    results = []
    barrier = threading.Barrier(2)

    def attempt(token):
        c = TestClient(create_app())
        barrier.wait()
        r = c.post("/api/director/start", headers=h(token), json={"segment_id": "S09"})
        results.append((token, r.status_code, r.json()))
        c.close()

    t1 = threading.Thread(target=attempt, args=("dir1-token",))
    t2 = threading.Thread(target=attempt, args=("dir2-token",))
    t1.start(); t2.start(); t1.join(); t2.join()
    codes = sorted(r[1] for r in results)
    assert codes == [200, 409], results
    conn = sqlite3.connect(path)
    n = conn.execute("SELECT COUNT(*) FROM segments WHERE status='airing'").fetchone()[0]
    starts = conn.execute("SELECT COUNT(*) FROM facts WHERE actual_end_sec IS NULL").fetchone()[0]
    conn.close()
    assert n == 1 and starts == 1


def test_pause_clock_freezes_and_restart_resumes(client_factory):
    c, make = client_factory
    prepare_all(c)
    assert c.post("/api/director/start", headers=h("dir1-token"),
                  json={"segment_id": "S09"}).status_code == 200
    r = c.post("/api/clock/pause", headers=h("dir1-token"), json={"note": "等主持人调整"})
    assert r.status_code == 200
    now1 = get_state(c)["program"]["now_sec"]
    time.sleep(0.6)
    now2 = get_state(c)["program"]["now_sec"]
    assert now1 == now2
    c.close()  # simulate full app restart: new TestClient on same DB
    c2 = make()
    with c2:
        st = get_state(c2, "dir1-token")
        assert st["current"]["id"] == "S09", "重启后继续当前在播段，不回到第一条"
        assert st["program"]["clock_running"] is False
        assert st["program"]["now_sec"] == pytest.approx(now2, abs=1.0)
        assert st["facts"][-1]["segment_id"] == "S09"


def test_late_script_to_airing_and_aired_keeps_snapshot(client):
    prepare_all(client)
    c = client
    assert c.post("/api/director/start", headers=h("dir1-token"),
                  json={"segment_id": "S09"}).status_code == 200
    before = get_state(c)["facts"][-1]
    snap_before = before["script_snapshot"]
    r = c.post("/api/segments/S09/script", headers=h("rep1-token"),
               json={"content": "迟交的新访谈稿：新增一个必问问题。"})
    assert r.status_code == 200
    st = get_state(c)
    fact = next(f for f in st["facts"] if f["segment_id"] == "S09")
    assert fact["script_snapshot"] == snap_before, "开播时快照不被迟交稿覆盖"
    assert fact["outline_snapshot"]
    late_events = [e for e in st["events"] if e["type"] == "late_script"]
    assert late_events and late_events[-1]["segment_id"] == "S09"
    # late script to an already aired segment stays archival
    r = c.post("/api/segments/S01/script", headers=h("host-token"),
               json={"content": "重写开场"})
    assert r.status_code == 403  # role guard
    r = c.post("/api/segments/S02/script", headers=h("rep2-token"),
               json={"content": "要闻补充稿"})
    assert r.status_code == 200
    st = get_state(c)
    f2 = next(f for f in st["facts"] if f["segment_id"] == "S02")
    assert f2["actual_start_sec"] == 11 * 3600 + 2 * 60 + 10
    assert f2["script_snapshot"] != "要闻补充稿"
    assert any(e["type"] == "late_script" and e["segment_id"] == "S02" for e in st["events"])


def test_withdraw_then_prep_messages_do_not_revive(client):
    r = client.post("/api/recovery/approve", headers=h("prod-token"),
                    json={"mode": "withdraw", "withdraw_ids": ["S11"]})
    assert r.status_code == 200
    r = client.post("/api/segments/S11/script", headers=h("rep1-token"),
                    json={"content": "撤后补交的服务资讯稿"})
    assert r.status_code == 200
    r = client.post("/api/segments/S11/audio", headers=h("rep1-token"), json={"ready": True})
    assert r.status_code == 200
    st = get_state(client)
    s11 = next(s for s in st["segments"] if s["id"] == "S11")
    assert s11["status"] == "withdrawn"
    assert s11["disposition"] == "withdrawn"
    ev = [e for e in st["events"] if e["type"] == "prep_after_withdraw"]
    assert len(ev) >= 2
    assert st["recovery"]["total_sec"] == 480


def test_reorder_keeps_airing_and_past_facts(client):
    prepare_all(client)
    assert client.post("/api/director/start", headers=h("dir1-token"),
                       json={"segment_id": "S09"}).status_code == 200
    facts_before = get_state(client)["facts"]
    r = client.post("/api/plan/reorder", headers=h("prod-token"),
                    json={"ordered_ids": ["S10", "S11", "S12", "S09"]})
    assert r.status_code == 409, "在播段不可被重新当成未播/移动"
    r = client.post("/api/plan/reorder", headers=h("prod-token"),
                    json={"ordered_ids": ["S11", "S10", "S12"]})
    assert r.status_code == 200, r.text
    st = get_state(client)
    assert st["current"]["id"] == "S09"
    assert [s["id"] for s in st["schedule"]] == ["S11", "S10", "S12"]
    assert st["facts"][:8] == facts_before[:8], "过去实际事实不被回写"


def test_stop_records_actual_and_unrecoverable_override(client):
    prepare_all(client)
    c = client
    # pause clock, then advance it near the hard point by continuing the show
    assert c.post("/api/director/start", headers=h("dir1-token"),
                  json={"segment_id": "S09"}).status_code == 200
    # move the paused clock to 12:10:30 (90s before hard point) via a director restart
    conn = dbmod.connect(c.db_path)
    dbmod.set_clock(conn, HARD - 90, False)
    conn.close()
    r = c.post("/api/director/stop", headers=h("dir1-token"), json={})
    assert r.status_code == 200
    st = get_state(c)
    dur = st["facts"][-1]["actual_end_sec"] - st["facts"][-1]["actual_start_sec"]
    assert dur == pytest.approx(390, abs=2), "从 12:04 开播到 12:10:30 的实际时长即 6:30"
    rec = st["recovery"]
    assert rec["unrecoverable"] is True
    assert rec["must_min_sec"] == 120
    assert rec["remaining_sec"] == 90
    r = approve_compress(c)
    assert r.status_code == 409
    assert "没有合法恢复方案" in (r.json()["detail"] or "")
    r = c.post("/api/override/request", headers=h("dir1-token"),
               json={"reason": "只剩 90 秒但必播台号最短需 120 秒，申请临时处置"})
    assert r.status_code == 200
    st = get_state(c)
    assert st["program"]["override_requested"] == 1
    r = c.post("/api/override/ack", headers=h("prod-token"))
    assert r.status_code == 200
    st = get_state(c)
    assert st["program"]["override_requested"] == 0
    assert st["approvals"][0]["mode"] == "override"


def test_compress_then_outline_reconfirm_required(client):
    prepare_all(client)
    r = approve_compress(client)
    assert r.status_code == 200, r.text
    st = get_state(client)
    s09 = next(s for s in st["segments"] if s["id"] == "S09")
    s10 = next(s for s in st["segments"] if s["id"] == "S10")
    assert s09["duration_sec"] == 120 and s09["outline_status"] == "needs_reconfirm"
    assert s09["outline_diff"]
    assert s10["outline_status"] == "needs_reconfirm"
    r = client.post("/api/director/start", headers=h("dir1-token"), json={"segment_id": "S09"})
    assert r.status_code == 409 and "重新确认" in r.json()["detail"]
    # confirming with the old (too-long) outline must fail
    r = client.post("/api/segments/S09/outline/confirm", headers=h("host-token"),
                    json={"text": "旧提纲", "points": [
                        {"key": "p1", "label": "a", "sec": 60},
                        {"key": "p2", "label": "b", "sec": 60},
                        {"key": "p3", "label": "c", "sec": 60}]})
    assert r.status_code == 409
    r = client.post("/api/segments/S09/outline/confirm", headers=h("host-token"),
                    json={"text": "压缩后提纲", "points": [
                        {"key": "p2", "label": "补水", "sec": 60},
                        {"key": "p3", "label": "参与", "sec": 60}]})
    assert r.status_code == 200, r.text
    st = get_state(client)
    s09 = next(s for s in st["segments"] if s["id"] == "S09")
    assert s09["outline_status"] == "confirmed"
    assert s09["outline_version"] >= 2
    # total after compress is exactly 480
    assert st["recovery"]["proposal"]["total_after_sec"] == 480


def test_recovery_pure_unrecoverable_and_compress_math():
    rows = [
        {"id": "A", "title": "A", "duration_sec": 300, "min_sec": 200, "expected_sec": 300,
         "must_play": False, "compressible": True, "can_withdraw": False, "outline_points": "[]"},
        {"id": "B", "title": "B", "duration_sec": 180, "min_sec": 180, "expected_sec": 180,
         "must_play": True, "compressible": False, "can_withdraw": False, "outline_points": "[]"},
    ]
    r = build_recovery(rows, 100, 100 + 150, 0)
    assert r["unrecoverable"] is True
    r2 = build_recovery(rows, 100, 100 + 480, 0)
    assert r2["unrecoverable"] is False
    assert r2["proposal"]["feasible"] is True


def test_clock_advance_is_guarded_and_moves_remaining(client):
    c = client
    # running clock cannot be advanced
    conn = dbmod.connect(c.db_path)
    dbmod.set_clock(conn, 12 * 3600 + 4 * 60, True)
    conn.close()
    r = c.post("/api/clock/advance", headers=h("dir1-token"), json={"seconds": 60})
    assert r.status_code == 409
    # pause first, then advance 3 minutes: remaining shrinks to 5:00
    assert c.post("/api/clock/pause", headers=h("dir1-token"), json={}).status_code == 200
    r = c.post("/api/clock/advance", headers=h("dir1-token"),
               json={"seconds": 180, "note": "演示拖时"})
    assert r.status_code == 200, r.text
    st = get_state(c)
    assert st["program"]["remaining_sec"] == pytest.approx(300, abs=1)
    assert st["recovery"]["gap_sec"] == 300
    assert st["recovery"]["total_sec"] == 600
    # advancing past the hard point is refused
    r = c.post("/api/clock/advance", headers=h("dir1-token"), json={"seconds": 301})
    assert r.status_code == 409


def test_local_audio_tone_endpoint(client):
    r = client.get("/api/audio/S12/tone.wav", headers=h("dir1-token"))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    assert len(r.content) > 1000
    r2 = client.get("/api/audio/S12/tone.wav")
    assert r2.status_code == 401


def test_compress_after_late_show_and_full_flow(client):
    c = client
    # pause and push the clock 3 minutes late: remaining 5:00 < 10:00 plan
    c.post("/api/clock/pause", headers=h("dir1-token"), json={})
    assert c.post("/api/clock/advance", headers=h("dir1-token"),
                  json={"seconds": 180}).status_code == 200
    rec = get_state(c)["recovery"]
    assert rec["gap_sec"] == 300
    # compress proposal can only absorb 2:00 of slack, so it is infeasible
    assert rec["proposal"]["feasible"] is False
    r = approve_compress(c)
    assert r.status_code == 409
    # withdrawing the 2:00 service segment leaves 8:00 > 5:00, still illegal
    r = c.post("/api/recovery/approve", headers=h("prod-token"),
               json={"mode": "withdraw", "withdraw_ids": ["S11"]})
    assert r.status_code == 409 and "超过" in r.json()["detail"]
